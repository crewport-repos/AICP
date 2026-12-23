"""Legate shared secure vault prototype. Synthetic data only.

Partial prototype of the key-wrap, messaging, and removal steps of the
acceptance test in crewport-repos/AICP issue #10. Not production code,
and not a reference implementation of the full acceptance test:
passkey enrollment, member acceptance flow, inbox, and handoff are not
implemented. See README.md for the exact claim boundary.

Properties demonstrated by the tests:

- Per-library group key, wrapped to each member agent key (X25519 ECDH,
  HKDF-SHA256, AES-256-GCM wrap). Each wrap is signed by the owner and
  binds library, membership version, and member id.
- The vault object holds no raw group key after setup. Send and
  receive unwrap the caller's own wrapped key. The store dump holds
  public cards, signed wrapped keys, signed envelopes, and the audit
  log. Routing and audit metadata are readable; payloads are
  ciphertext. Recipient is routing, not confidentiality: every current
  member can decrypt every message in a key version they hold.
- Membership changes require the recorded owner, authenticated against
  the stored public card. Duplicate member ids are rejected. Joining
  and removal both rotate the group key before the next write.
- Signed messages binding sender, recipient, library, membership
  version, message id, and payload (Ed25519). Replay is rejected
  within one process; the seen-message set is not persisted.
- Acknowledgement only for a message the signer actually received,
  with a verifier for the original sender.
- Removal protects future writes only. It cannot recall plaintext or
  keys a member already copied. Historical envelopes stay readable by
  remaining members through per-version wrapped keys and member cards.
- Audit entries are hash-chained and signed by the acting member;
  verify_audit checks both.

Out of scope, tracked in issue #10: passkey unlock of a member
wrapping key (WebAuthn PRF or equivalent), agent key custody behind
an isolated broker, authenticated roster distribution, search and
indexing plaintext exposure, recovery paths.

Attribution: Human-Curated, AI-Enabled.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import uuid
from dataclasses import dataclass, field

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def unb64(text: str) -> bytes:
    return base64.b64decode(text.encode("ascii"))


def canonical(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


@dataclass
class AgentIdentity:
    """One agent, separate signing and decryption keys.

    Private keys live with the agent, never in the vault store. In
    production these sit behind an isolated broker that authenticates
    the calling workload and enforces scope; see issue #10.
    """

    agent_id: str
    sign_key: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    wrap_key: X25519PrivateKey = field(default_factory=X25519PrivateKey.generate)

    def public_card(self) -> dict:
        """AICP-shaped public identity card. Public keys only."""
        return {
            "agent_id": self.agent_id,
            "sign_pub": b64(
                self.sign_key.public_key().public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw
                )
            ),
            "wrap_pub": b64(
                self.wrap_key.public_key().public_bytes(
                    serialization.Encoding.Raw, serialization.PublicFormat.Raw
                )
            ),
        }

    def sign(self, payload: bytes) -> str:
        return b64(self.sign_key.sign(payload))


def _wrap_context(library_id: str, version: int, member_id: str) -> bytes:
    return canonical(
        {"library": library_id, "membership_version": version, "member": member_id}
    )


def wrap_group_key(
    group_key: bytes, member_card: dict, owner: AgentIdentity,
    library_id: str, version: int,
) -> dict:
    context = _wrap_context(library_id, version, member_card["agent_id"])
    ephemeral = X25519PrivateKey.generate()
    shared = ephemeral.exchange(
        X25519PublicKey.from_public_bytes(unb64(member_card["wrap_pub"]))
    )
    kek = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None,
        info=b"legate-vault-wrap" + context,
    ).derive(shared)
    nonce = os.urandom(12)
    wrapped = {
        "member": member_card["agent_id"],
        "membership_version": version,
        "ephemeral_pub": b64(
            ephemeral.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
        ),
        "nonce": b64(nonce),
        "ciphertext": b64(AESGCM(kek).encrypt(nonce, group_key, context)),
    }
    wrapped["issuer"] = owner.agent_id
    wrapped["signature"] = owner.sign(canonical(wrapped))
    return wrapped


def unwrap_group_key(
    wrapped: dict, member: AgentIdentity, owner_card: dict, library_id: str
) -> bytes:
    if wrapped["member"] != member.agent_id:
        raise ValueError("wrapped key issued to another member")
    signed = {k: v for k, v in wrapped.items() if k != "signature"}
    Ed25519PublicKey.from_public_bytes(unb64(owner_card["sign_pub"])).verify(
        unb64(wrapped["signature"]), canonical(signed)
    )
    context = _wrap_context(library_id, wrapped["membership_version"], member.agent_id)
    shared = member.wrap_key.exchange(
        X25519PublicKey.from_public_bytes(unb64(wrapped["ephemeral_pub"]))
    )
    kek = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None,
        info=b"legate-vault-wrap" + context,
    ).derive(shared)
    return AESGCM(kek).decrypt(
        unb64(wrapped["nonce"]), unb64(wrapped["ciphertext"]), context
    )


class Vault:
    """Vault store: public cards, signed wraps, envelopes, audit log.

    Holds no raw group key. Callers unwrap their own wrapped key for
    each operation, so running this object alone grants no plaintext.
    """

    def __init__(self, library_id: str, owner: AgentIdentity):
        self.library_id = library_id
        self.owner_id = owner.agent_id
        self.membership_version = 1
        # version -> {agent_id: public card}; kept for historical reads
        self.rosters: dict[int, dict[str, dict]] = {}
        # version -> {agent_id: signed wrapped key}
        self.wrapped_keys: dict[int, dict[str, dict]] = {}
        self.envelopes: list[dict] = []
        self.audit: list[dict] = []
        self._seen_message_ids: set[str] = set()
        self._received: dict[str, dict] = {}
        group_key = AESGCM.generate_key(bit_length=256)
        card = owner.public_card()
        self.rosters[1] = {owner.agent_id: card}
        self.wrapped_keys[1] = {
            owner.agent_id: wrap_group_key(group_key, card, owner, library_id, 1)
        }
        self._log("enroll", actor=owner, subject=owner.agent_id)

    # -- membership -----------------------------------------------------

    @property
    def members(self) -> dict[str, dict]:
        return self.rosters[self.membership_version]

    def _authenticate(self, agent: AgentIdentity) -> dict:
        card = self.members.get(agent.agent_id)
        if card is None:
            raise PermissionError(f"{agent.agent_id} is not a current member")
        if card != agent.public_card():
            raise PermissionError("presented keys do not match the stored card")
        return card

    def _require_owner(self, agent: AgentIdentity) -> None:
        self._authenticate(agent)
        if agent.agent_id != self.owner_id:
            raise PermissionError("membership changes require the owner")

    def _rotate(self, owner: AgentIdentity, roster: dict[str, dict]) -> None:
        """New membership version, fresh group key, signed wraps."""
        self.membership_version += 1
        group_key = AESGCM.generate_key(bit_length=256)
        self.rosters[self.membership_version] = roster
        self.wrapped_keys[self.membership_version] = {
            member_id: wrap_group_key(
                group_key, card, owner, self.library_id, self.membership_version
            )
            for member_id, card in roster.items()
        }

    def invite(self, owner: AgentIdentity, invitee: AgentIdentity) -> None:
        self._require_owner(owner)
        if invitee.agent_id in self.members:
            raise ValueError(f"duplicate member id {invitee.agent_id}")
        roster = dict(self.members)
        roster[invitee.agent_id] = invitee.public_card()
        self._rotate(owner, roster)
        self._log("invite", actor=owner, subject=invitee.agent_id)
        self._log("rekey", actor=owner, subject=self.library_id)

    def remove(self, owner: AgentIdentity, agent_id: str) -> None:
        self._require_owner(owner)
        if agent_id == self.owner_id:
            raise ValueError("owner removal needs an ownership transfer first")
        if agent_id not in self.members:
            raise KeyError(agent_id)
        roster = {k: v for k, v in self.members.items() if k != agent_id}
        self._rotate(owner, roster)
        self._log("remove", actor=owner, subject=agent_id)
        self._log("rekey", actor=owner, subject=self.library_id)

    # -- keys -------------------------------------------------------------

    def _key_for(self, agent: AgentIdentity, version: int) -> bytes:
        wrapped = self.wrapped_keys[version].get(agent.agent_id)
        if wrapped is None:
            raise PermissionError(
                f"{agent.agent_id} holds no key for version {version}"
            )
        owner_card = self.rosters[version][self.owner_id]
        return unwrap_group_key(wrapped, agent, owner_card, self.library_id)

    # -- messages --------------------------------------------------------

    def send(self, sender: AgentIdentity, recipient_id: str, plaintext: str) -> dict:
        self._authenticate(sender)
        if recipient_id not in self.members:
            raise PermissionError(f"{recipient_id} is not a current member")
        message_id = uuid.uuid4().hex
        nonce = os.urandom(12)
        header = {
            "kind": "message",
            "library": self.library_id,
            "membership_version": self.membership_version,
            "message_id": message_id,
            "sender": sender.agent_id,
            "recipient": recipient_id,
            "nonce": b64(nonce),
        }
        group_key = self._key_for(sender, self.membership_version)
        ciphertext = AESGCM(group_key).encrypt(
            nonce, plaintext.encode(), canonical(header)
        )
        envelope = dict(header, ciphertext=b64(ciphertext))
        envelope["signature"] = sender.sign(canonical(envelope))
        self.envelopes.append(envelope)
        self._log("message", actor=sender, subject=message_id)
        return envelope

    def receive(self, recipient: AgentIdentity, envelope: dict) -> str:
        self._authenticate(recipient)
        if envelope.get("kind") != "message":
            raise ValueError("not a message envelope")
        if envelope["recipient"] != recipient.agent_id:
            raise ValueError("envelope addressed to another agent")
        if envelope["message_id"] in self._seen_message_ids:
            raise ValueError("replay rejected")
        version = envelope["membership_version"]
        sender_card = self.rosters.get(version, {}).get(envelope["sender"])
        if sender_card is None:
            raise ValueError("sender was not a member at that version")
        signed = {k: v for k, v in envelope.items() if k != "signature"}
        Ed25519PublicKey.from_public_bytes(unb64(sender_card["sign_pub"])).verify(
            unb64(envelope["signature"]), canonical(signed)
        )
        group_key = self._key_for(recipient, version)
        header = {k: envelope[k] for k in (
            "kind", "library", "membership_version", "message_id",
            "sender", "recipient", "nonce",
        )}
        plaintext = AESGCM(group_key).decrypt(
            unb64(envelope["nonce"]), unb64(envelope["ciphertext"]), canonical(header)
        )
        self._seen_message_ids.add(envelope["message_id"])
        self._received[envelope["message_id"]] = envelope
        return plaintext.decode()

    def acknowledge(self, recipient: AgentIdentity, envelope: dict) -> dict:
        """Acknowledge only a message this signer actually received."""
        self._authenticate(recipient)
        message_id = envelope.get("message_id")
        if message_id not in self._received:
            raise ValueError("cannot acknowledge a message not received")
        original = self._received[message_id]
        if original["recipient"] != recipient.agent_id:
            raise ValueError("only the addressed recipient can acknowledge")
        ack = {
            "kind": "ack",
            "library": self.library_id,
            "membership_version": self.membership_version,
            "message_id": message_id,
            "sender": recipient.agent_id,
            "recipient": original["sender"],
        }
        ack["signature"] = recipient.sign(canonical(ack))
        self.envelopes.append(ack)
        self._log("ack", actor=recipient, subject=message_id)
        return ack

    def verify_ack(self, sender: AgentIdentity, ack: dict) -> bool:
        """Original sender verifies a signed acknowledgement."""
        self._authenticate(sender)
        if ack.get("kind") != "ack" or ack.get("recipient") != sender.agent_id:
            raise ValueError("acknowledgement not addressed to this sender")
        original = next(
            (e for e in self.envelopes
             if e.get("kind") == "message" and e["message_id"] == ack["message_id"]),
            None,
        )
        if original is None or original["sender"] != sender.agent_id:
            raise ValueError("no matching sent message")
        if original["recipient"] != ack["sender"]:
            raise ValueError("acknowledgement from the wrong member")
        acker_card = self.rosters[original["membership_version"]][ack["sender"]]
        signed = {k: v for k, v in ack.items() if k != "signature"}
        Ed25519PublicKey.from_public_bytes(unb64(acker_card["sign_pub"])).verify(
            unb64(ack["signature"]), canonical(signed)
        )
        return True

    # -- audit and store view ----------------------------------------------

    def verify_audit(self) -> bool:
        prev = "genesis"
        for entry in self.audit:
            body = {k: v for k, v in entry.items() if k not in ("hash", "signature")}
            digest = hashlib.sha256(prev.encode() + canonical(body)).hexdigest()
            if digest != entry["hash"]:
                return False
            card = self.rosters[entry["membership_version"]].get(entry["actor"])
            if card is None:
                return False
            try:
                Ed25519PublicKey.from_public_bytes(unb64(card["sign_pub"])).verify(
                    unb64(entry["signature"]), entry["hash"].encode()
                )
            except Exception:
                return False
            prev = entry["hash"]
        return True

    def store_dump(self) -> str:
        """Everything at rest, as a repository inspection would see it."""
        return json.dumps(
            {
                "library": self.library_id,
                "owner": self.owner_id,
                "membership_version": self.membership_version,
                "rosters": {str(k): v for k, v in self.rosters.items()},
                "wrapped_keys": {
                    str(k): v for k, v in self.wrapped_keys.items()
                },
                "envelopes": self.envelopes,
                "audit": self.audit,
            },
            indent=2,
            sort_keys=True,
        )

    def _log(self, event: str, actor: AgentIdentity, subject: str) -> None:
        entry = {
            "seq": len(self.audit) + 1,
            "ts": int(time.time()),
            "event": event,
            "actor": actor.agent_id,
            "subject": subject,
            "membership_version": self.membership_version,
        }
        prev = self.audit[-1]["hash"] if self.audit else "genesis"
        entry["hash"] = hashlib.sha256(prev.encode() + canonical(entry)).hexdigest()
        entry["signature"] = actor.sign(entry["hash"].encode())
        self.audit.append(entry)
