"""Acceptance tests for the Legate shared secure vault prototype.

Covers the key-wrap, messaging, acknowledgement, membership, removal,
and audit steps of crewport-repos/AICP issue #10. Passkey enrollment,
member acceptance flow, inbox, and handoff are not implemented and
not tested here.

Run: python3 -m unittest test_vault -v
Dependency: cryptography (see requirements.txt).

Attribution: Human-Curated, AI-Enabled.
"""

import unittest

from cryptography.exceptions import InvalidSignature, InvalidTag

from vault import AESGCM, AgentIdentity, Vault, canonical, unb64, unwrap_group_key


class VaultAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.agent_a = AgentIdentity("agent-a")
        self.agent_b = AgentIdentity("agent-b")
        self.vault = Vault("legate-bridge", owner=self.agent_a)
        self.vault.invite(self.agent_a, self.agent_b)

    def test_signed_message_ack_and_verify(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "handoff: review PR")
        self.assertEqual(
            self.vault.receive(self.agent_b, envelope), "handoff: review PR"
        )
        ack = self.vault.acknowledge(self.agent_b, envelope)
        self.assertTrue(self.vault.verify_ack(self.agent_a, ack))

    def test_ack_requires_receipt(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "unread")
        with self.assertRaises(ValueError):
            self.vault.acknowledge(self.agent_b, envelope)
        with self.assertRaises(ValueError):
            self.vault.acknowledge(self.agent_b, {"message_id": "invented"})

    def test_store_dump_has_no_plaintext_or_raw_key(self):
        secret = "synthetic-secret-marker-12345"
        self.vault.send(self.agent_a, "agent-b", secret)
        dump = self.vault.store_dump()
        self.assertNotIn(secret, dump)
        group_key = self.vault._key_for(
            self.agent_a, self.vault.membership_version
        )
        import base64

        self.assertNotIn(base64.b64encode(group_key).decode(), dump)
        self.assertNotIn(group_key.hex(), dump)

    def test_replay_rejected_within_process(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "once")
        self.vault.receive(self.agent_b, envelope)
        with self.assertRaises(ValueError):
            self.vault.receive(self.agent_b, envelope)

    def test_tamper_rejected(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "authentic")
        forged = dict(envelope, recipient="agent-a")
        with self.assertRaises((InvalidSignature, ValueError)):
            self.vault.receive(self.agent_a, forged)

    def test_membership_requires_owner_and_real_keys(self):
        agent_c = AgentIdentity("agent-c")
        with self.assertRaises(PermissionError):
            self.vault.invite(self.agent_b, agent_c)
        with self.assertRaises(PermissionError):
            self.vault.remove(self.agent_b, "agent-a")
        impostor = AgentIdentity("agent-a")
        with self.assertRaises(PermissionError):
            self.vault.remove(impostor, "agent-b")
        with self.assertRaises(ValueError):
            self.vault.invite(self.agent_a, AgentIdentity("agent-b"))

    def test_wrapped_key_tamper_rejected(self):
        version = self.vault.membership_version
        wrapped = dict(self.vault.wrapped_keys[version]["agent-b"])
        wrapped["ciphertext"] = wrapped["ciphertext"][::-1]
        owner_card = self.vault.members["agent-a"]
        with self.assertRaises(InvalidSignature):
            unwrap_group_key(wrapped, self.agent_b, owner_card, "legate-bridge")

    def test_removal_blocks_new_and_keeps_history(self):
        old_version = self.vault.membership_version
        old_wrapped = dict(self.vault.wrapped_keys[old_version]["agent-b"])
        owner_card = self.vault.members["agent-a"]
        old_key = unwrap_group_key(
            old_wrapped, self.agent_b, owner_card, "legate-bridge"
        )
        history = self.vault.send(self.agent_a, "agent-b", "before removal")

        agent_c = AgentIdentity("agent-c")
        self.vault.invite(self.agent_a, agent_c)
        self.vault.remove(self.agent_a, "agent-b")
        envelope = self.vault.send(self.agent_a, "agent-c", "after removal")

        # Positive control: a remaining member reads the new message.
        self.assertEqual(
            self.vault.receive(agent_c, envelope), "after removal"
        )
        # Removed member is refused, and the old key cannot decrypt.
        with self.assertRaises(PermissionError):
            self.vault.receive(self.agent_b, envelope)
        header = {k: envelope[k] for k in (
            "kind", "library", "membership_version", "message_id",
            "sender", "recipient", "nonce",
        )}
        with self.assertRaises(InvalidTag):
            AESGCM(old_key).decrypt(
                unb64(envelope["nonce"]),
                unb64(envelope["ciphertext"]),
                canonical(header),
            )
        # Historical envelope stays readable by a remaining member
        # who held that version. Agent A re-reads via a fresh vault
        # view: receive is addressed to B, so decrypt directly.
        hist_header = {k: history[k] for k in (
            "kind", "library", "membership_version", "message_id",
            "sender", "recipient", "nonce",
        )}
        hist_key = self.vault._key_for(self.agent_a, history["membership_version"])
        self.assertEqual(
            AESGCM(hist_key).decrypt(
                unb64(history["nonce"]),
                unb64(history["ciphertext"]),
                canonical(hist_header),
            ).decode(),
            "before removal",
        )

    def test_join_rotates_key(self):
        before = self.vault.send(self.agent_a, "agent-b", "pre-join")
        agent_c = AgentIdentity("agent-c")
        self.vault.invite(self.agent_a, agent_c)
        with self.assertRaises(PermissionError):
            self.vault._key_for(agent_c, before["membership_version"])

    def test_audit_sequence_and_chain(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "audit me")
        self.vault.receive(self.agent_b, envelope)
        self.vault.acknowledge(self.agent_b, envelope)
        self.vault.remove(self.agent_a, "agent-b")
        events = [entry["event"] for entry in self.vault.audit]
        self.assertEqual(
            events,
            ["enroll", "invite", "rekey", "message", "ack", "remove", "rekey"],
        )
        self.assertTrue(self.vault.verify_audit())
        self.vault.audit[3]["actor"] = "agent-b"
        self.assertFalse(self.vault.verify_audit())


if __name__ == "__main__":
    unittest.main()
