#!/usr/bin/env python3
"""Normalisasi + dedupe + validasi entri domain untuk Hackathon Berantas Web Ilegal di Indo.

Aturan panitia (https://imphnen.dev/hackaton-anti-judol/info#aturan):
- Entri: satu link/domain, http/https, tanpa port, tanpa username/password,
  bukan alamat IP atau localhost, maksimal 300 karakter.
- Dua link dianggap sama kalau bentuk catatnya sama. Yang dibuang saat dicatat:
  http/https, www., huruf besar di nama domain, query setelah ?, bagian setelah #,
  dan garis miring di akhir. Path tetap dihitung dan peka huruf besar-kecil.
- Subdomain dihitung berbeda (blog.tokobudi.id != tokobudi.id).

Cara pakai:
    python normalisasi-duplikat.py daftar.txt
    python normalisasi-duplikat.py daftar.txt -o bersih.txt

daftar.txt berisi satu URL per baris (boleh http/https atau domain polos).
Output: daftar ternormalisasi yang unik dan valid, plus laporan duplikat & tidak valid.
"""

import argparse
import ipaddress
import re
import sys


def normalize(raw: str) -> str:
    """Ubah satu URL menjadi bentuk catat menurut aturan panitia."""
    u = raw.strip()
    if "://" in u:
        u = u.split("://", 1)[1]
    # buang user:pass@ bila ada
    if "@" in u:
        u = u.split("@", 1)[1]
    # buang query dan fragment
    u = u.split("?", 1)[0].split("#", 1)[0]
    # pisah host dan path
    if "/" in u:
        host, path = u.split("/", 1)
        path = "/" + path
    else:
        host, path = u, ""
    host = host.lower()
    if host.startswith("www."):
        host = host[4:]
    # buang port
    if ":" in host:
        host = host.split(":", 1)[0]
    # buang garis miring di akhir
    path = path.rstrip("/")
    return host + path


def validation_error(raw: str, norm: str) -> str | None:
    """Kembalikan alasan penolakan, atau None kalau formatnya sah."""
    u = raw.strip()
    if not u:
        return "baris kosong"
    if len(u) > 300:
        return "lebih dari 300 karakter"
    scheme = ""
    if "://" in u:
        scheme = u.split("://", 1)[0].lower()
        if scheme not in ("http", "https"):
            return f"skema '{scheme}' bukan http/https"
    if "@" in u.split("://", 1)[-1].split("/", 1)[0]:
        return "mengandung username/password"
    host = norm.split("/", 1)[0]
    if not host:
        return "tidak ada domain"
    # port terdeteksi dari input asli
    host_part = u.split("://", 1)[-1].split("/", 1)[0].split("@", 1)[-1]
    if ":" in host_part:
        return "mengandung port"
    if host == "localhost" or host.endswith(".localhost"):
        return "localhost tidak boleh"
    try:
        ipaddress.ip_address(host)
        return "alamat IP tidak boleh"
    except ValueError:
        pass
    if not re.fullmatch(r"[a-z0-9.-]+", host) or ".." in host:
        return "domain tidak valid"
    return None


def main() -> int:
    ap = argparse.ArgumentParser(description="Normalisasi & dedupe entri hackathon anti-judol.")
    ap.add_argument("input", help="file berisi satu URL per baris")
    ap.add_argument("-o", "--output", help="file output daftar bersih (default: stdout)")
    args = ap.parse_args()

    with open(args.input, encoding="utf-8") as f:
        lines = [ln.strip() for ln in f if ln.strip()]

    seen: dict[str, str] = {}
    dups: list[tuple[str, str]] = []
    invalid: list[tuple[str, str]] = []

    for raw in lines:
        norm = normalize(raw)
        err = validation_error(raw, norm)
        if err:
            invalid.append((raw, err))
            continue
        if norm in seen:
            dups.append((raw, seen[norm]))
        else:
            seen[norm] = raw

    out_lines = sorted(seen)
    if args.output:
        with open(args.output, "w", encoding="utf-8") as f:
            f.write("\n".join(out_lines) + ("\n" if out_lines else ""))
    else:
        print("\n".join(out_lines))

    print(f"\nTotal baris: {len(lines)}", file=sys.stderr)
    print(f"Valid & unik: {len(seen)}", file=sys.stderr)
    print(f"Duplikat: {len(dups)}", file=sys.stderr)
    for raw, first in dups:
        print(f"  DUPLIKAT: {raw}  (sama dengan {first})", file=sys.stderr)
    print(f"Tidak valid: {len(invalid)}", file=sys.stderr)
    for raw, err in invalid:
        print(f"  TIDAK VALID: {raw}  ({err})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
