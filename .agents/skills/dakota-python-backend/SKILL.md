---
name: dakota-python-backend
description: Develops and maintains Dakota Python, FastAPI, SQLite, API contracts, asynchronous services and backend architecture.
---

# dakota-python-backend

## Engineering rules
- Follow existing project architecture.
- Use asynchronous operations where appropriate.
- Validate API inputs and outputs.
- Prevent circular imports.
- Avoid blocking requests with slow external providers.
- Use bounded caches and controlled background workers.
- Handle database transactions safely.
- Keep API schemas synchronized with frontend consumers.
- Add regression tests for repaired functionality.
