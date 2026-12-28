"""Offline successor to the historic generator.py resource inventory.

Enumerates the same Material Symbols axes without downloading 504 fonts or
invoking shell commands. Hashes local operator-provided font files only.
"""
import argparse
import hashlib
import itertools
import json
from pathlib import Path


def variants():
    for family,size,grad,weight,fill in itertools.product(
            ("Outlined","Rounded","Sharp"),(20,24,40,48),(-25,0,200),
            range(100,800,100),(1,0)):
        yield {"family":family,"optical_size":size,"grade":grad,"weight":weight,"fill":fill,
               "filename":f"Material_Symbols_{family}-{size}-{weight}-{fill}_{grad}.ttf"}


def checksums(directory):
    root=Path(directory)
    if not root.is_dir() or root.is_symlink():
        raise ValueError("use a regular operator-owned directory")
    result={}
    for path in sorted(root.iterdir()):
        if path.suffix.lower() not in (".ttf",".otf",".woff2") or path.is_symlink() or not path.is_file():
            continue
        if len(result)>=1024 or path.stat().st_size>64*1024*1024:
            raise ValueError("font inventory exceeds limit")
        with path.open("rb") as f:
            result[path.name]=hashlib.file_digest(f,"sha256").hexdigest()
    return result


def main(argv=None):
    cli=argparse.ArgumentParser(description="Offline Material Symbols matrix or checksum inventory")
    cli.add_argument("--fonts",type=Path,help="local font directory; omit to enumerate combinations")
    args=cli.parse_args(argv)
    try:
        result=checksums(args.fonts) if args.fonts else list(variants())
    except (ValueError,OSError) as exc:
        cli.error(str(exc))
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 0


if __name__=="__main__":
    raise SystemExit(main())
