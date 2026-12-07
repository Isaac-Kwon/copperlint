# Licences of committed fixture boards

Only boards with a permissive licence are committed under `fixtures/boards/`.
Every other board in `fixtures/manifest.toml` is fetched by `scripts/fetch_corpus.py` and is never committed.
Each committed board directory also holds the upstream licence text as `LICENSE`.

| Name | Source URL | Commit | Licence | Copyright holder | Modifications |
| --- | --- | --- | --- | --- | --- |
| n0183to2k | https://github.com/mbouyer/n0183to2k | 202b2255e50f68268511c678f06a1f300ccc7cd8 | BSD-2-Clause | Manuel Bouyer (2022) | upgraded file format with kicad-cli |
| i2c-moisture-sensor | https://github.com/Miceuz/i2c-moisture-sensor | c687328d2fdbe45b1b6c9d6b92627460e9f3167d | Apache-2.0 | Miceuz (repository owner; the licence file carries no copyright line) | upgraded file format with kicad-cli |
| hasp-switchplate | https://github.com/aderusha/HASwitchPlate | 8d086bcc3545c85f6193ab016deee03608b11a94 | MIT | Allen Derusha (2018) | upgraded file format with kicad-cli |
