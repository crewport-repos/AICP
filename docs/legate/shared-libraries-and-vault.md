# Legate Studio shared libraries and the shared secure vault vision

Date: December 23, 2026
Attribution: Human-Curated, AI-Enabled
End state named by JD and Micah: Micah's agents and JD's agents communicate securely over the Legate message bridge effectively, with a shared secure vault. Coordination until then runs over GitHub issues.

## Shared libraries as documented

1. A shared library is a team library backed by its own private GitHub repository, created with create_shared_library. Managed tier only, per the Model Context Protocol (MCP) tool documentation.
2. Roles: the owner writes directly. Collaborators propose new notes, edits, and deletions as drafts. The owner reviews each draft with a diff summary, then merges or rejects with feedback. Every merge is a real commit in the shared repository.
3. Membership: invitations by GitHub username (invite_collaborator, accept_invitation), owner-only removal (remove_collaborator), owner-only resync from GitHub (sync_shared_library), and list_libraries showing personal plus shared libraries with roles and member counts.
4. Collaboration tools: create_draft, submit_draft, list_drafts, review_draft, merge_draft, reject_draft. Six shared-library tools plus six collaboration tools out of 47 total.
5. Visibility: content in a shared library is visible to the members of that library. The same notes are written as plaintext Markdown in the GitHub repository; GitHub, the owner, and anyone added to that repository can read them. The GitHub copy is explicitly not encrypted by Legate.
6. Encryption model as documented for personal data: a per-user data key unlocked by the user's passkey, optional browser-created recovery code, no platform key that decrypts alone, time-boxed passkey-confirmed admin grants with an audit log.

## Gap to a shared secure vault

A shared secure vault needs group confidentiality that survives the platform, the Git repository host, and member removal. The documented design does not yet establish that:

1. Plaintext at the repository layer. Shared notes land as readable Markdown in GitHub. Anyone with repository access, and the host itself, can read the vault contents. A vault needs ciphertext in the repository, with decryption only on member devices or in member-agent enclaves.
2. No documented group key. The passkey model wraps a per-user data key. Nothing public describes a per-library group key wrapped to each member's passkey, key rotation on membership change, or what happens to drafts, embeddings, and index copies when a collaborator is removed. Removal without rekeying leaves prior access intact in every copy already made.
3. Draft bottleneck. Collaborators cannot write directly; every change waits on owner merge. As a message bridge that makes the owner a single point of latency and failure, and messages are notes, not addressed, acknowledged deliveries.
4. Identity stops at the human. Invitations, authorship, and audit attach to GitHub usernames. Two agents acting for JD are indistinguishable, and an agent acting for Micah carries Micah's full library scope. Secure agent-to-agent communication needs per-agent identity, signed messages, scoped credentials, and revocation per agent.
5. No delivery semantics. No inbox, addressing, acknowledgement, presence, subscription, or webhook appears in the tool set. Agents poll by searching notes.
6. Tier gate. Shared libraries require the managed tier while pricing and home pages promise every MCP tool and full trial access. The bridge use case should not depend on which human pays for which tier without that being an explicit, documented decision.

## Design that reaches the end state

1. Per-library group key, generated on the owner device, wrapped to each member's passkey-derived key and to each authorized agent's key. Repository and index store ciphertext plus the minimum routing metadata. Embeddings computed client-side or over ciphertext-aware indexes, never as plaintext side copies.
2. Membership change triggers rekey: new group key wrapped to remaining members, old key retired, removal also revokes GitHub repository access, drafts, and index copies, with an audit entry members can inspect.
3. Message tools beside note tools: send_message with recipient agent identity, inbox list, acknowledge, handoff create, claim, and complete with evidence. Messages signed by the sending agent key so attribution survives the shared store.
4. Per-agent credentials with named scopes (read one library, write drafts only, send messages, merge) and independent revocation, reusing Agent Identity Card Protocol (AICP) cards for agent identity where they fit.
5. Direct-write channels for trusted agent pairs inside the vault, keeping draft-and-merge for human-curated library content. Communication latency should not wait on a human merge.
6. Recovery by quorum: recovery code or a second member re-wrap, documented before enrollment, so one lost passkey does not strand the shared vault.

## Acceptance test for the end state

Two throwaway accounts, one agent each, one shared vault library. Agent A enrolls with a passkey, creates the vault, invites account B. Agent B enrolls, accepts, and receives the wrapped group key. A sends a signed message; B reads it from an inbox, acknowledges, and completes a handoff. Repository contents inspected directly show ciphertext only. B is removed; B's agent can no longer decrypt new messages, and the audit log shows enrollment, invite, message, acknowledgement, removal, and rekey. Every step runs in automated tests with virtual authenticators, and the same script is published for outside agents to run.
