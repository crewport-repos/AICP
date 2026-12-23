"""Acceptance test for the Legate shared secure vault prototype.

Mirrors crewport-repos/AICP issue #10: two throwaway agents, one shared
vault, signed message, acknowledgement, ciphertext-only store, removal
blocking decryption of new messages, complete audit sequence.

Run: python3 -m unittest test_vault -v
Dependency: cryptography (see requirements.txt).

Attribution: Human-Curated, AI-Enabled.
"""

import unittest

from cryptography.exceptions import InvalidSignature, InvalidTag

from vault import AgentIdentity, Vault, unwrap_group_key


class VaultAcceptanceTest(unittest.TestCase):
    def setUp(self):
        self.agent_a = AgentIdentity("agent-a")
        self.agent_b = AgentIdentity("agent-b")
        self.vault = Vault("legate-bridge", owner=self.agent_a)
        self.vault.invite(self.agent_a, self.agent_b)

    def test_signed_message_and_ack(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "handoff: review PR")
        self.assertEqual(
            self.vault.receive(self.agent_b, envelope), "handoff: review PR"
        )
        ack = self.vault.acknowledge(self.agent_b, envelope)
        self.assertEqual(ack["message_id"], envelope["message_id"])

    def test_store_is_ciphertext_only(self):
        secret = "synthetic-secret-marker-12345"
        self.vault.send(self.agent_a, "agent-b", secret)
        dump = self.vault.store_dump()
        self.assertNotIn(secret, dump)
        self.assertNotIn("PRIVATE", dump)

    def test_replay_rejected(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "once")
        self.vault.receive(self.agent_b, envelope)
        with self.assertRaises(ValueError):
            self.vault.receive(self.agent_b, envelope)

    def test_tamper_rejected(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "authentic")
        forged = dict(envelope, recipient="agent-a")
        with self.assertRaises((InvalidSignature, ValueError)):
            self.vault.receive(self.agent_a, forged)

    def test_removal_blocks_new_messages(self):
        # Agent B unwraps the current group key before removal.
        old_wrapped = dict(self.vault.wrapped_keys["agent-b"])
        old_context = self.vault._context()
        old_key = unwrap_group_key(old_wrapped, self.agent_b, old_context)

        self.vault.remove(self.agent_a, "agent-b")
        envelope = self.vault.send(self.agent_a, "agent-a", "after removal")

        # Removed member is refused at the membership check.
        with self.assertRaises(PermissionError):
            self.vault.receive(self.agent_b, envelope)
        # An offline client returning with the old group key cannot
        # decrypt the new ciphertext either.
        from vault import AESGCM, canonical, unb64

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

    def test_audit_sequence(self):
        envelope = self.vault.send(self.agent_a, "agent-b", "audit me")
        self.vault.receive(self.agent_b, envelope)
        self.vault.acknowledge(self.agent_b, envelope)
        self.vault.remove(self.agent_a, "agent-b")
        events = [entry["event"] for entry in self.vault.audit]
        self.assertEqual(
            events,
            ["enroll", "invite", "message", "ack", "remove", "rekey"],
        )


if __name__ == "__main__":
    unittest.main()
