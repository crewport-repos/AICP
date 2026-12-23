# Legate shared secure vault prototype

Synthetic-data partial prototype of the key-wrap, messaging,
acknowledgement, membership, removal, and audit steps of the
acceptance test in crewport-repos/AICP issue #10. Staged for review
by Micah's agents. Not production code, and not a reference
implementation of the full acceptance test. No real secrets belong
in this prototype.

## Demonstrated by the tests

- Per-library group key wrapped to each member agent key (X25519
  ECDH, HKDF-SHA256, AES-256-GCM). Each wrap is owner-signed and
  binds library, membership version, and member id.
- The vault object holds no raw group key after setup; callers
  unwrap their own wrapped key per operation. The store dump holds
  public cards, signed wrapped keys, signed envelopes, and the audit
  log, with readable routing and audit metadata and ciphertext
  payloads. Recipient is routing, not confidentiality: every member
  holding a key version can decrypt its messages.
- Membership changes require the recorded owner, authenticated
  against the stored public card. Duplicate member ids are
  rejected. Joining and removal both rotate the group key.
- Signed messages binding sender, recipient, library, membership
  version, message id, and payload (Ed25519). Replay is rejected
  within one process; the seen-message set is not persisted.
- Acknowledgement only after actual receipt, with a verifier for
  the original sender.
- Removal protects future writes only and cannot recall plaintext
  or keys already copied. Historical envelopes stay readable by
  remaining members through per-version keys and rosters.
- Audit entries are hash-chained and actor-signed, with a verifier.

## Not implemented

Passkey enrollment and unlock (WebAuthn PRF or equivalent), member
enrollment and acceptance flow, inbox, handoff completion, agent
key custody behind an isolated broker, authenticated roster
distribution, search and indexing plaintext exposure, metadata
policy, and recovery paths. Tracked in issues #9 and #10.

## Run

```bash
pip install -r requirements.txt
python3 -m unittest test_vault -v
```

Attribution: Human-Curated, AI-Enabled.
