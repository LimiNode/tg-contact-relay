# Optional web reply-contact policy

Existing configurations use `legacy` mode: the prior email validation and free-form
`reply_contact` remain compatible. Strict mode is an explicit instance choice:

```yaml
contact:
  validation:
    mode: strict
    allow_email: true
    social_profiles: [telegram, bluesky, vk, x, linkedin]
```

The strict policy applies to both `reply_contact` and the legacy `email` field.
If both are present, `reply_contact` retains precedence. Rejection returns HTTP 422
before CAPTCHA verification and delivery. Incoming rate limits still apply.
CAPTCHA, consent, delivery reservations and retry behavior remain unchanged.
Telegram conversations and inbound email processing are unaffected.

Email is checked syntactically, including Unicode local names and IDN domains;
quoted local names are outside this policy. Social links require HTTPS, an exact
host and a recognized profile path. Userinfo, explicit ports, fragments, controls,
encoded separators, dot segments, unknown query parameters and known service
sections are rejected. Common tracking parameters are permitted. Phone numbers,
bare handles and arbitrary text/sites are rejected. This does not establish that
an account exists, accepts messages, or belongs to the sender. No network probes
or redirects are performed. Optional configured services are `facebook`,
`instagram`, `discord` and `teams`; only personal/profile URL forms are accepted.

`tests/fixtures/reply-contact-cases.json` is shared byte-for-byte with the website's
JS policy. Both suites must pass before changing either implementation.
The shared corpus covers the supported common Unicode examples and IDN length
boundaries. Browser Unicode tables and Python's Unicode/IDNA tables may differ
for rare or newly assigned characters: client acceptance is a preliminary check,
and the server may still return 422. It remains the authoritative boundary.

For coordinated rollout, first release and install the compatible backend while
keeping `mode: legacy`; then opt the instance into strict mode and run synthetic
checks with test doubles. Deploy the matching frontend only after backend
acceptance. Existing permissive clients may receive 422 for newly disallowed
contacts. To roll back, restore the frontend and set `mode: legacy`; no data
migration is needed. This PR does not deploy or enable the policy on any server.
