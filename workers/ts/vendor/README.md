# Search Unicode data

Text search used Rust regex 1.13.1 with regex-syntax 0.8.11 and Unicode
16.0.0. The Worker uses the same Unicode data for property aliases, property
ranges, word assertions, and simple case folds so platform Unicode updates do
not silently change an existing query or its cursors. Source:
[Unicode 16 UCD](https://www.unicode.org/Public/16.0.0/ucd/), as generated in
[regex-syntax 0.8.11](https://docs.rs/crate/regex-syntax/0.8.11/source/src/unicode_tables/).
[The Unicode license](UNICODE-LICENSE.txt) applies to the bundled data.

The compact delta-coded tables in `src/unicode16-data.ts` are checked in.
Ordinary TypeScript builds do not execute or require a Rust compiler. To
refresh the encoding for this fixed Unicode version, pass the unpacked
0.8.11 crate's `src/unicode_tables` directory to
`python workers/ts/tools/generate_unicode16.py`. A deliberate Unicode-version
change needs a compatibility review against the released search engine.
