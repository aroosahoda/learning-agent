# Learning Agent

Local-first agentic AI tutor. Design: `docs/architecture.md`. Roadmap phase: **1 - Foundation** (this repo state).

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest                                                   # all green before you touch anything
python -m modules.cli init && python -m modules.cli start "My topic" && python -m modules.cli validate
```

Read next: `docs/PHASE1_PLAN.md` (what/who/when) and `docs/COLLABORATION.md` (how we work).

## State Directory Safety and Session Locking

The `.alvar/` directory stores project-specific learning state.

- Path helpers validate session IDs and reject unsafe path components, path traversal, and existing symbolic links.
- Initialization is idempotent and preserves existing learner data and review queue contents.
- Managed directories use `0700` permissions on POSIX systems, while initialization files use `0600`.
- A dedicated initialization lock prevents cooperating processes from initializing state simultaneously.
- Each learning session has an independent file lock that protects session creation, resumption, and mutations.
- The `Session.drive()` context manager provides exclusive ownership throughout an active session operation or learning loop.
- Concurrent attempts to acquire an occupied session lock fail immediately.
- Session locks are released when their context exits, including when exceptions occur.

The locking implementation supports Windows and POSIX systems. POSIX-specific permission tests require a compatible operating system.

- Missing session Markdown files are reconstructed from the event log during resumption, without overwriting existing session notes.
- Callers must hold the `Session.drive()` context throughout active learning loops; creating or resuming a Session object alone does not retain exclusive ownership.


### Security Scope

These safeguards protect against accidental path traversal, existing symbolic links, and concurrent access by cooperating processes. They do not provide complete protection against malicious local processes performing concurrent filesystem replacement.
