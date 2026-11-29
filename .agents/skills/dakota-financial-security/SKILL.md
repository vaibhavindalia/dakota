---
name: dakota-financial-security
description: Secures Dakota financial services, authentication, API endpoints, webhooks, credentials, user data and model artifacts.
---

# dakota-financial-security

## Engineering rules
- Never expose API keys, tokens or session credentials.
- Validate and sanitize all external inputs.
- Authenticate sensitive endpoints.
- Apply rate limits and request timeouts.
- Verify webhook signatures and prevent replay attacks.
- Protect portfolio and personal financial information.
- Never deserialize untrusted model artifacts.
- Do not log secrets or sensitive user data.
- Require approval for destructive security or database changes.
