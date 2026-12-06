#!/usr/bin/env python3
"""LOOPS optional web visual verification plugin.

Playwright is imported lazily inside `run()`. If Playwright is not installed,
the script exits 1 with the install commands on stderr.
"""

import argparse
import os
import re
import sys
from pathlib import Path


def slugify(url):
    s = re.sub(r"^https?://", "", url)
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s)
    return s.strip("_") or "root"


def parse_viewports(spec):
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "x" not in part:
            raise ValueError(f"invalid viewport '{part}', expected WxH")
        w, h = part.split("x", 1)
        out.append((int(w), int(h)))
    return out


def build_parser():
    p = argparse.ArgumentParser(prog="web_visual.py", description="LOOPS web visual proof plugin.")
    p.add_argument("--base-url", default="http://localhost:4321")
    p.add_argument("--urls", default="/", help="Comma-separated URL paths.")
    p.add_argument("--viewports", default="1440x900,390x844", help="Comma-separated WxH.")
    p.add_argument("--out-dir", default=".loops/artifacts/evidence")
    p.add_argument("--prefix", default=None, help="Defaults to bolt_$LOOPS_BOLT.")
    p.add_argument("--timeout", type=int, default=30000, help="Navigation timeout in ms.")
    return p


def run(args):
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        sys.stderr.write(
            "error: Playwright is not installed.\n"
            "Install it with:\n"
            "  pip install playwright\n"
            "  playwright install chromium\n"
        )
        return 1

    prefix = args.prefix
    if prefix is None:
        prefix = f"bolt_{os.environ.get('LOOPS_BOLT', '01')}"

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    urls = [u.strip() for u in args.urls.split(",") if u.strip()]
    viewports = parse_viewports(args.viewports)
    schemes = ["light", "dark"]

    failures = []
    total = 0

    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for url in urls:
                for (w, h) in viewports:
                    for scheme in schemes:
                        total += 1
                        context = browser.new_context(
                            viewport={"width": w, "height": h},
                            color_scheme=scheme,
                        )
                        page = context.new_page()
                        console_errors = []
                        bad_responses = []
                        # Bind the per-page lists via default args to avoid
                        # late-binding closures capturing the loop variable.
                        page.on("console", lambda msg, errs=console_errors: errs.append(msg.text) if msg.type == "error" else None)
                        page.on("response", lambda resp, rs=bad_responses: rs.append((resp.status, resp.url)) if resp.status >= 400 else None)

                        full_url = args.base_url.rstrip("/") + "/" + url.lstrip("/")
                        try:
                            page.goto(full_url, wait_until="networkidle", timeout=args.timeout)
                        except Exception as exc:
                            failures.append((url, (w, h), scheme, f"navigation failed: {exc}"))
                            context.close()
                            continue

                        slug = slugify(url)
                        shot = out_dir / f"{prefix}_{slug}_{w}x{h}_{scheme}.png"
                        try:
                            page.screenshot(path=str(shot), full_page=True)
                        except Exception as exc:
                            failures.append((url, (w, h), scheme, f"screenshot failed: {exc}"))
                            context.close()
                            continue

                        scroll_w = page.evaluate("document.documentElement.scrollWidth")
                        client_w = page.evaluate("document.documentElement.clientWidth")
                        if scroll_w > client_w:
                            failures.append((url, (w, h), scheme,
                                            f"horizontal overflow: scrollWidth={scroll_w} > clientWidth={client_w}"))
                        if console_errors:
                            sample = "; ".join(console_errors[:3])
                            failures.append((url, (w, h), scheme,
                                            f"{len(console_errors)} console.error messages; first up to 3: {sample}"))
                        if bad_responses:
                            sample = "; ".join(f"{s} {u}" for s, u in bad_responses[:3])
                            failures.append((url, (w, h), scheme,
                                            f"{len(bad_responses)} HTTP responses >= 400; first up to 3: {sample}"))
                        context.close()
        finally:
            browser.close()

    print(f"web_visual: {total} checks run, {len(failures)} failures")
    if failures:
        for url, (w, h), scheme, reason in failures:
            sys.stderr.write(f"FAIL {url} {w}x{h} {scheme}: {reason}\n")
        sys.stderr.write("Fix the failing checks above (DOM overflow, console errors, or HTTP errors).\n")
        return 1
    return 0


def main(argv=None):
    args = build_parser().parse_args(argv)
    sys.exit(run(args))


if __name__ == "__main__":
    main()
