"""apk_check — فحص APK قبل التسليم: manifest، الحزمة، الأصول، التوقيع."""
from __future__ import annotations

import re
import sys
import zipfile


def check(path: str) -> dict:
    out = {"path": path, "ok": False, "issues": []}
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        out["entries"] = len(names)
        out["has_manifest"] = "AndroidManifest.xml" in names
        out["signed"] = any(n.startswith("META-INF/") and n.endswith((".RSA", ".DSA", ".EC"))
                            for n in names)
        out["dex"] = any(n.endswith(".dex") for n in names)
        asset = [n for n in names if n.startswith("assets/public/index.html")]
        out["web_asset"] = bool(asset)
        if asset:
            html = z.read(asset[0]).decode("utf-8", "ignore")
            out["asset_bytes"] = len(html)
            out["asset_title"] = (re.search(r"<title>([^<]*)</title>", html) or [None, ""])[1]
            out["asset_rtl"] = 'dir="rtl"' in html
        if out["has_manifest"]:
            raw = z.read("AndroidManifest.xml").decode("utf-16-le", "ignore")
            pkg = re.findall(r"com\.zakai[\w.]*", raw)
            out["package"] = pkg[0] if pkg else ""
    if not out["has_manifest"]:
        out["issues"].append("no AndroidManifest.xml")
    if not out["signed"]:
        out["issues"].append("not signed")
    if not out["web_asset"]:
        out["issues"].append("index.html missing from assets")
    if not out.get("asset_rtl"):
        out["issues"].append("web asset not rtl")
    out["ok"] = not out["issues"]
    return out


if __name__ == "__main__":
    print(check(sys.argv[1] if len(sys.argv) > 1 else "app.apk"))
