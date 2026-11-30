"""Re-encode Unicode data from regex-syntax 0.8.11 for the TS matcher.

The Rust package is an offline reference during data generation only. Runtime
and ordinary builds consume the checked-in tables and require no Rust toolchain.
"""
from __future__ import annotations

import argparse
from base64 import b64encode
import json
from pathlib import Path
import re
from typing import Iterable

Range = tuple[int, int]
CHAR = r"'(?:\\u\{[0-9a-fA-F]+\}|\\x[0-9a-fA-F]{2}|\\[\\'0rnt]|[^'\\\n])'"
FAMILIES = {
    "Binary": "property_bool",
    "General_Category": "general_category",
    "Script": "script",
    "Script_Extensions": "script_extension",
    "Age": "age",
    "Grapheme_Cluster_Break": "grapheme_cluster_break",
    "Word_Break": "word_break",
    "Sentence_Break": "sentence_break",
}


def rune(token: str) -> int:
    value = token[1:-1]
    if value.startswith("\\u{"):
        return int(value[3:-1], 16)
    if value.startswith("\\x"):
        return int(value[2:], 16)
    if value.startswith("\\"):
        value = {"0": "\0", "r": "\r", "n": "\n", "t": "\t", "'": "'", "\\": "\\"}[value[1:]]
    return ord(value)


def pairs(source: str) -> list[Range]:
    pattern = rf"\(\s*({CHAR}),\s*({CHAR}),?\s*\)"
    tokens = re.findall(pattern, source)
    if re.sub(pattern, "", source).strip(", \t\r\n"):
        raise ValueError("unparsed value in Unicode range table")
    return [(rune(left), rune(right)) for left, right in tokens]


def varints(values: Iterable[int]) -> str:
    encoded = bytearray()
    for value in values:
        if value < 0:
            raise ValueError("unsorted values")
        while value >= 128:
            encoded.append((value & 127) | 128)
            value >>= 7
        encoded.append(value)
    return b64encode(encoded).decode("ascii")


def range_numbers(ranges: Iterable[Range]) -> Iterable[int]:
    previous = -1
    for low, high in ranges:
        yield low - previous - 1
        yield high - low
        previous = high


def load_data(folder: Path, source: str) -> dict[str, str]:
    content = (folder / f"{source}.rs").read_text(encoding="utf-8")
    if "Unicode version: 16.0.0." not in content:
        raise ValueError(f"unexpected Unicode version in {source}")
    fmt = r"pub const (\w+): &'static \[\(char, char\)\]\s*=\s*&\[(.*?)\];"
    arrays = {name: varints(range_numbers(pairs(values))) for name, values in re.findall(fmt, content, re.S)}
    if source == "perl_word":
        return arrays
    by_name = re.search(r"pub const BY_NAME: .*?=\s*&\[(.*?)\];", content, re.S)
    if by_name is None:
        raise ValueError(f"missing BY_NAME in {source}")
    return {name: arrays[key] for name, key in re.findall(r'\(\s*"([^"]+)",\s*(\w+),?\s*\)', by_name[1])}


def string_pairs(source: str) -> dict[str, str]:
    return dict(re.findall(r'\(\s*"([^"]+)",\s*"([^"]+)",?\s*\)', source))


def fold_numbers(source: str) -> Iterable[int]:
    previous = 0
    for token, body in re.findall(rf"\(({CHAR}),\s*&\[(.*?)\]\)", source, re.S):
        address = rune(token)
        values = [rune(value) for value in re.findall(CHAR, body)]
        yield address - previous
        yield len(values)
        yield from values
        previous = address


def generate(folder: Path) -> str:
    encoded = {family: load_data(folder, source) for family, source in FAMILIES.items()}
    names = string_pairs((folder / "property_names.rs").read_text(encoding="utf-8"))
    values = (folder / "property_values.rs").read_text(encoding="utf-8")
    aliases = {name: string_pairs(body) for name, body in re.findall(r'\(\s*"([^"]+)",\s*&\[(.*?)\],?\s*\)', values, re.S)}
    if set(aliases) != set(FAMILIES) - {"Binary"}:
        raise ValueError(f"unexpected Unicode property families: {set(aliases)!r}")
    fold = varints(fold_numbers((folder / "case_folding_simple.rs").read_text(encoding="utf-8")))
    header = (
        "// Generated via tools/generate_unicode16.py from regex-syntax 0.8.11\n"
        "// Unicode 16.0.0 tables (https://www.unicode.org/Public/16.0.0/ucd/).\n"
        "// See vendor/UNICODE-LICENSE.txt for the Unicode data license.\n"
    )
    objects = {
        "encodedProperties": ("Record<string, Record<string, string>>", encoded),
        "propertyNames": ("Record<string, string>", names),
        "propertyValues": ("Record<string, Record<string, string>>", aliases),
        "encodedWord": ("string", load_data(folder, "perl_word")["PERL_WORD"]),
        "encodedCaseFolds": ("string", fold),
    }
    license_text = (folder / "LICENSE-UNICODE").read_text(encoding="utf-8")
    notice = "COPYRIGHT AND PERMISSION NOTICE" + license_text.split("COPYRIGHT AND PERMISSION NOTICE", 1)[1]
    return header + "/*!\n" + notice.rstrip() + "\n*/\n" + "\n".join(
        f"export const {name}: {annotation} = {json.dumps(data, sort_keys=True, indent=2, ensure_ascii=True)};"
        for name, (annotation, data) in objects.items()
    ) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tables", type=Path, help="regex-syntax 0.8.11 src/unicode_tables")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    (root / "src/unicode16-data.ts").write_text(generate(args.tables), encoding="utf-8")
    (root / "vendor/UNICODE-LICENSE.txt").write_bytes((args.tables / "LICENSE-UNICODE").read_bytes())


if __name__ == "__main__":
    main()
