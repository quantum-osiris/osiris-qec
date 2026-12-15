# Lesson 02 — Provenance and receipts
Contemporaneous submission receipts are written at submission time and bound to job IDs, manifest
digest, graph digest. Retrospective recovery receipts are labeled `retrospective_submission_recovery`
and never presented as contemporaneous. RFC 8785 JCS canonicalization (UTF-16 key order, compact
separators, control-char escaping) makes digests cross-runtime stable. Missing metadata is
recorded as missing, never fabricated.
