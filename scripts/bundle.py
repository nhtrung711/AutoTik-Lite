"""Assemble standalone userscripts locally, without fetching scripts at runtime."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVICES = ("follow", "likes", "views")


def assemble(service):
    if service not in SERVICES:
        raise ValueError(f"Unknown service: {service}")
    shared = (ROOT / "shared.js").read_text(encoding="utf-8-sig")
    parts = re.split(r"^// @section (\w+)\n", shared, flags=re.M)
    sections = dict(zip(parts[1::2], parts[2::2]))
    source = (ROOT / (service + ".js")).read_text(encoding="utf-8-sig")
    if service in ("follow", "likes"):
        desktop = (ROOT / "desktop.js").read_text(encoding="utf-8")
        if source.count("    // @desktop\n") != 1:
            raise ValueError(f"Missing desktop section in {service}")
        source = source.replace("    // @desktop\n", desktop)
    marker = r"^    // @shared (\w+)\n"
    if re.findall(marker, source, re.M) != parts[1::2] or len(sections) != len(parts)//2:
        raise ValueError(f"Invalid shared sections in {service}")
    return re.sub(marker, lambda m: sections[m[1]], source, flags=re.M)


if __name__ == "__main__":
    output = ROOT.parent / "dist"
    output.mkdir(exist_ok=True)
    for service in SERVICES:
        (output / f"{service}.user.js").write_text(assemble(service), encoding="utf-8")
