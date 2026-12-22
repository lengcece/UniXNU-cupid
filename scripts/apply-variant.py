#!/usr/bin/env python3
"""Apply one prebuilt bring-up candidate overlay to a clean device checkout.

Variant layout (under variants/<name>/):
  variant.json   {"xnu_patches": ["...patch"], "device_patch": "device.patch"}
  xnu/*.patch    XNU patches appended to the device XNU series (in listed order)
  device.patch   patch applied to board.toml/package before the build resolves config

This keeps baseline builds byte-identical when matrix.variant == "baseline".
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: apply-variant.py <variant>", file=sys.stderr)
        return 2
    name = sys.argv[1]
    variant_dir = ROOT / "variants" / name
    config_path = variant_dir / "variant.json"
    if not config_path.is_file():
        print(f"unknown variant: {name}", file=sys.stderr)
        return 2
    config = json.loads(config_path.read_text())
    print(f"variant {name}: {config.get('description', '')}")

    device_patch = config.get("device_patch")
    if device_patch:
        patch_path = variant_dir / device_patch
        r = subprocess.run(
            ["git", "-C", str(ROOT), "apply", "--whitespace=nowarn", str(patch_path)],
            text=True, capture_output=True)
        if r.returncode:
            print(f"device patch failed: {patch_path}\n{r.stderr}", file=sys.stderr)
            return 1
        print(f"applied device patch {device_patch}")

    remove_args = set(config.get("kernel_args_remove", []))
    if remove_args:
        board = ROOT / "board.toml"
        data = board.read_bytes()
        match = re.search(rb"(?ms)^kernel_args = \[.*?\]", data)
        if not match:
            print("kernel_args line not found in board.toml", file=sys.stderr)
            return 1
        body = b"\n".join(line.split(b"#", 1)[0] for line in match.group(0).splitlines())
        tokens = [tok for tok in re.findall(rb'"([^"]*)"', body)
                  if tok.decode() not in remove_args]
        line = b"kernel_args = [" + b", ".join(b'"' + tok + b'"' for tok in tokens) + b"]"
        board.write_bytes(data[:match.start()] + line + data[match.end():])
        print("removed kernel args:", ", ".join(sorted(remove_args)))

    for arg in config.get("kernel_args_append", []):
        board = ROOT / "board.toml"
        data = board.read_bytes()
        match = re.search(rb"(?ms)^kernel_args = \[.*?\]", data)
        if not match:
            print("kernel_args line not found in board.toml", file=sys.stderr)
            return 1
        line = match.group(0)
        encoded = arg.encode()
        if f'"{arg}"'.encode() not in line:
            if not line.endswith(b"]"):
                print("unexpected kernel_args line ending", file=sys.stderr)
                return 1
            line = line[:-1] + b', "' + encoded + b'"]'
            board.write_bytes(data[:match.start()] + line + data[match.end():])
            print(f"appended kernel arg {arg}")

    remove_series = set(config.get("xnu_series_remove", []))
    if remove_series:
        series = ROOT / "patches" / "xnu" / "series"
        lines = series.read_text().splitlines()
        kept = [line for line in lines if line.strip() not in remove_series]
        if len(kept) == len(lines):
            print("xnu series entries not found:", ", ".join(sorted(remove_series)), file=sys.stderr)
            return 1
        series.write_text("\n".join(kept) + "\n")
        print("removed XNU series:", ", ".join(sorted(remove_series)))

    xnu_patches = config.get("xnu_patches", [])
    if xnu_patches:
        series = ROOT / "patches" / "xnu" / "series"
        text = series.read_text()
        lines = []
        for entry in xnu_patches:
            source = variant_dir / "xnu" / entry
            if not source.is_file():
                print(f"missing xnu patch: {source}", file=sys.stderr)
                return 1
            dest_name = f"variant-{name}-{source.name}"
            dest = ROOT / "patches" / "xnu" / dest_name
            shutil.copyfile(source, dest)
            lines.append(dest_name)
        with series.open("a") as f:
            if text and not text.endswith("\n"):
                f.write("\n")
            f.write(f"\n# candidate variant {name}\n")
            for line in lines:
                f.write(line + "\n")
        print("appended XNU series:", ", ".join(lines))

    return 0


if __name__ == "__main__":
    raise SystemExit(main())