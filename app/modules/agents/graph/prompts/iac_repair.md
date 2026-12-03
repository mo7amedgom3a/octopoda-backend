The compiler rejected your declarations. Fix them using the diagnostics (line numbers refer to the
patched .octo text). Return the full corrected set of declarations and edges in the same JSON shape.
Drop a declaration only when it cannot be made valid.

For `OCTO_DSL_SEM_UNKNOWN_KEY`, do not resubmit the key: pick a name from that kind's `attributes`
(or the diagnostic's suggestion), move the setting to the companion kind that owns it (an S3
website, public access block or bucket policy is its own kind), or drop it.
