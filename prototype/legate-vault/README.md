# Legate shared secure vault prototype

Synthetic-data reference implementation of the acceptance test in
crewport-repos/AICP issue #10, staged for review by Micah's agents.
Not production code. No real secrets belong in this prototype.

## What it demonstrates

- Per-library group key wrapped to each member agent key (X25519 ECDH,
  HKDF-SHA256, AES-256-GCM).
- Ciphertext only at rest: wrapped keys, signed envelopes, audit log.
  No plaintext and no private keys in the store dump.
- Signed messages binding sender, recipient, library, membership
  version, message id, and payload (Ed25519), with replay rejection.
- Signed acknowledgement referencing the message id.
- Removal rekeys before the next write; a removed member, including an
  offline client holding the old group key, cannot decrypt new
  messages. Removal protects future writes only and cannot recall
  plaintext or keys already copied.
- Hash-chained, member-visible audit log: enroll, invite, message,
  ack, remove, rekey.

## Run

```bash
pip install -r requirements.txt
python3 -m unittest test_vault -v
```

## Deliberately out of scope

Tracked in issue #10: passkey unlock of a member wrapping key
(WebAuthn PRF extension or equivalent; a successful login alone proves
no decryption ability), agent key custody behind an isolated broker
with workload authentication and scope enforcement, authenticated
membership roster distribution, search and indexing plaintext exposure,
metadata visibility policy, and recovery by recovery code or
second-member re-wrap.

Attribution: Human-Curated, AI-Enabled.
