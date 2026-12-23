"""Legate shared secure vault prototype. Synthetic data only.

Reference implementation of the acceptance test in crewport-repos/AICP
issue #10. Not production code. Properties demonstrated:

- Per-library group key, wrapped to each member agent key (X25519 ECDH,
  HKDF-SHA256, AES-256-GCM wrap).
- Ciphertext only at rest: the vault store holds wrapped keys, signed
  envelopes, and ciphertext. No plaintext, no private keys.
- Signed messages binding sender, recipient, library, membership
  version, message id, and payload (Ed25519). Replay rejected.
- Acknowledgement as a signed envelope referencing the message id.
- Removal rekeys the library before the next write. A removed member
  holding the old group key cannot decrypt new messages. Removal
  protects future writes only; it cannot recall plaintext or keys a
  member already copied.
- Member-visible audit log of enrollment, invite, message,
  acknowledgement, removal, and rekey.

Out of scope for the prototype, tracked in issue #10: passkey unlock of
a member wrapping key (WebAuthn PRF or equivalent), agent key custody
behind an isolated broker, search and indexing plaintext exposure,
recovery by recovery code or second-member re-wrap.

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


def wrap_group_key(group_key: bytes, member_wrap_pub_b64: str, context: bytes) -> dict:
    ephemeral = X25519PrivateKey.generate()
    shared = ephemeral.exchange(
        X25519PublicKey.from_public_bytes(unb64(member_wrap_pub_b64))
    )
    kek = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"legate-vault-wrap" + context
    ).derive(shared)
    nonce = os.urandom(12)
    ciphertext = AESGCM(kek).encrypt(nonce, group_key, context)
    return {
        "ephemeral_pub": b64(
            ephemeral.public_key().public_bytes(
                serialization.Encoding.Raw, serialization.PublicFormat.Raw
            )
        ),
        "nonce": b64(nonce),
        "ciphertext": b64(ciphertext),
    }


def unwrap_group_key(wrapped: dict, member: AgentIdentity, context: bytes) -> bytes:
    shared = member.wrap_key.exchange(
        X25519PublicKey.from_public_bytes(unb64(wrapped["ephemeral_pub"]))
    )
    kek = HKDF(
        algorithm=hashes.SHA256(), length=32, salt=None, info=b"legate-vault-wrap" + context
    ).derive(shared)
    return AESGCM(kek).decrypt(unb64(wrapped["nonce"]), unb64(wrapped["ciphertext"]), context)


class Vault:
    """Ciphertext-only vault store, the shape a repository would hold."""

    def __init__(self, library_id: str, owner: AgentIdentity):
        self.library_id = library_id
        self.membership_version = 1
        self.members: dict[str, dict] = {}  # agent_id -> public card
        self.wrapped_keys: dict[str, dict] = {}  # agent_id -> wrapped group key
        self.envelopes: list[dict] = []
        self.audit: list[dict] = []
        self._seen_message_ids: set[str] = set()
        self._group_key = AESGCM.generate_key(bit_length=256)
        self._add_member(owner, actor=owner.agent_id, event="enroll")

    # -- membership -----------------------------------------------------

    def _context(self) -> bytes:
        return canonical(
            {"library": self.library_id, "membership_version": self.membership_version}
        )

    def _add_member(self, agent: AgentIdentity, actor: str, event: str) -> None:
        card = agent.public_card()
        self.members[agent.agent_id] = card
        self.wrapped_keys[agent.agent_id] = wrap_group_key(
            self._group_key, card["wrap_pub"], self._context()
        )
        self._log(event, actor=actor, subject=agent.agent_id)

    def invite(self, owner: AgentIdentity, invitee: AgentIdentity) -> None:
        self._require_member(owner.agent_id)
        self._add_member(invitee, actor=owner.agent_id, event="invite")

    def remove(self, owner: AgentIdentity, agent_id: str) -> None:
        """Remove a member and rekey before any further write."""
        self._require_member(owner.agent_id)
        if agent_id not in self.members:
            raise KeyError(agent_id)
        del self.members[agent_id]
        self.membership_version += 1
        self._group_key = AESGCM.generate_key(bit_length=256)
        self.wrapped_keys = {
            member_id: wrap_group_key(
                self._group_key, card["wrap_pub"], self._context()
            )
            for member_id, card in self.members.items()
        }
        self._log("remove", actor=owner.agent_id, subject=agent_id)
        self._log("rekey", actor=owner.agent_id, subject=self.library_id)

    # -- messages --------------------------------------------------------

    def send(self, sender: AgentIdentity, recipient_id: str, plaintext: str) -> dict:
        self._require_member(sender.agent_id)
        self._require_member(recipient_id)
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
        ciphertext = AESGCM(self._group_key).encrypt(
            nonce, plaintext.encode(), canonical(header)
        )
        envelope = dict(header, ciphertext=b64(ciphertext))
        envelope["signature"] = sender.sign(canonical(envelope))
        self.envelopes.append(envelope)
        self._log("message", actor=sender.agent_id, subject=message_id)
        return envelope

    def receive(self, recipient: AgentIdentity, envelope: dict) -> str:
        """Verify signature, membership, replay, then decrypt."""
        self._require_member(recipient.agent_id)
        if envelope["recipient"] != recipient.agent_id:
            raise ValueError("envelope addressed to another agent")
        if envelope["message_id"] in self._seen_message_ids:
            raise ValueError("replay rejected")
        sender_card = self.members.get(envelope["sender"])
        if sender_card is None:
            raise ValueError("sender is not a current member")
        signed = {k: v for k, v in envelope.items() if k != "signature"}
        Ed25519PublicKey.from_public_bytes(unb64(sender_card["sign_pub"])).verify(
            unb64(envelope["signature"]), canonical(signed)
        )
        group_key = unwrap_group_key(
            self.wrapped_keys[recipient.agent_id], recipient, self._context()
        )
        header = {k: envelope[k] for k in (
            "kind", "library", "membership_version", "message_id",
            "sender", "recipient", "nonce",
        )}
        plaintext = AESGCM(group_key).decrypt(
            unb64(envelope["nonce"]), unb64(envelope["ciphertext"]), canonical(header)
        )
        self._seen_message_ids.add(envelope["message_id"])
        return plaintext.decode()

    def acknowledge(self, recipient: AgentIdentity, envelope: dict) -> dict:
        self._require_member(recipient.agent_id)
        ack = {
            "kind": "ack",
            "library": self.library_id,
            "membership_version": self.membership_version,
            "message_id": envelope["message_id"],
            "sender": recipient.agent_id,
            "recipient": envelope["sender"],
        }
        ack["signature"] = recipient.sign(canonical(ack))
        self.envelopes.append(ack)
        self._log("ack", actor=recipient.agent_id, subject=envelope["message_id"])
        return ack

    # -- store view --------------------------------------------------------

    def store_dump(self) -> str:
        """Everything at rest, as a repository inspection would see it."""
        return json.dumps(
            {
                "library": self.library_id,
                "membership_version": self.membership_version,
                "members": self.members,
                "wrapped_keys": self.wrapped_keys,
                "envelopes": self.envelopes,
                "audit": self.audit,
            },
            indent=2,
            sort_keys=True,
        )

    def _require_member(self, agent_id: str) -> None:
        if agent_id not in self.members:
            raise PermissionError(f"{agent_id} is not a current member")

    def _log(self, event: str, actor: str, subject: str) -> None:
        entry = {
            "seq": len(self.audit) + 1,
            "ts": int(time.time()),
            "event": event,
            "actor": actor,
            "subject": subject,
            "membership_version": self.membership_version,
        }
        prev = self.audit[-1]["hash"] if self.audit else "genesis"
        entry["hash"] = hashlib.sha256(prev.encode() + canonical(entry)).hexdigest()
        self.audit.append(entry)
