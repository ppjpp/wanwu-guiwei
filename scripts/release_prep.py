#!/usr/bin/env python3
"""
One-shot verification & release preparation pipeline for Wanwu Guiwei (v5.8+):
  1. Read-only verification (--verify-only):
       - sprite_masks.js 1:1 coverage check
       - surface_grounding.py audit --all-configured (0 failing)
       - fix_overlaps.py --all --dry-run (Gate 8D 0 ambiguous)
       - tw_compile offline Tailwind CSS missing=0 check
       - validate_levels.py full Gate 1-9 + 8D suite
  2. Full release prep (default):
       - Optional APP_VERSION semver bump (patch / minor) in index.html
       - Regenerate sprite_masks.js, lobby showcase before-preview JPGs, full grounding + Gate 1-9 + 8D validation
       - Build Xiaohongshu <= 10 MiB HD WebP offline package (scripts/build_minitool.py)

Never pushes to GitHub automatically (per on-demand push policy).

Examples:
  python3 scripts/release_prep.py --verify-only
  python3 scripts/release_prep.py --bump patch
  python3 scripts/release_prep.py --bump none --skip-minitool
"""
import argparse, os, re, subprocess, sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(SCRIPT_DIR)
HTML_PATH = os.path.join(ROOT, 'index.html')


def bump_version(kind):
    html = open(HTML_PATH, encoding='utf-8').read()
    m = re.search(r"const APP_VERSION\s*=\s*'v(\d+)\.(\d+)\.(\d+)'", html)
    assert m, "APP_VERSION not found in index.html"
    maj, min_, pat = int(m.group(1)), int(m.group(2)), int(m.group(3))
    old_v = f'v{maj}.{min_}.{pat}'
    if kind == 'none':
        print(f'[VER] Keeping {old_v}')
        return old_v
    if kind == 'minor':
        min_ += 1
        pat = 0
    else:
        pat += 1
    new_v = f'v{maj}.{min_}.{pat}'
    html = html.replace(f"const APP_VERSION = '{old_v}'", f"const APP_VERSION = '{new_v}'", 1)
    html = re.sub(r"const ASSET_VER\s*=\s*'[^']+'", f"const ASSET_VER = '{new_v.lstrip('v')}'", html, count=1)
    # Also refresh fallback static text inside lobby version badges
    html = re.sub(r'(id="lobby-(?:title-version|version-tag)"[^>]*>)v\d+\.\d+\.\d+(</span>)', rf'\g<1>{new_v}\g<2>', html)
    with open(HTML_PATH, 'w', encoding='utf-8') as f:
        f.write(html)
    print(f'[VER] Bumped APP_VERSION: {old_v} -> {new_v}')
    return new_v


def run_step(title, cmd):
    print(f'\n=== {title} ===')
    res = subprocess.run(cmd, cwd=ROOT)
    if res.returncode != 0:
        print(f'[FAIL] Step failed: {title}')
        sys.exit(res.returncode)


def run_verify_only():
    sys.path.insert(0, SCRIPT_DIR)
    import tw_compile

    run_step('1/5 Check Offline Sprite Masks (1:1)', ['python3', 'scripts/gen_sprite_masks.py', '--check'])
    run_step('2/5 Audit 2.5D Surface Grounding (All Configured)', ['python3', 'scripts/surface_grounding.py', 'audit', '--all-configured'])
    run_step('3/5 Dry-Run Gate 8D Anti-Micro-Overlap Audit', ['python3', 'scripts/fix_overlaps.py', '--all', '--dry-run'])

    print('\n=== 4/5 Verify Offline Tailwind CSS (missing=0) ===')
    html = open(HTML_PATH, encoding='utf-8').read()
    css, auto_cnt, tok_cnt = tw_compile.build_offline_tailwind_css(html)
    print(f'[PASS] Tailwind CSS: {tok_cnt} tokens, {auto_cnt} auto-compiled, missing=0 ({len(css):,} bytes)')

    run_step('5/5 Full Gate 1-9 + Gate 8D Validation', ['python3', 'scripts/validate_levels.py'])
    print('\n[ALL GREEN] Read-only full verification suite passed cleanly!')


def main():
    ap = argparse.ArgumentParser(description='Run verification or release preparation pipeline (local only, no git push).')
    ap.add_argument('--verify-only', action='store_true', help='Run read-only full suite (masks/grounding/overlaps/Tailwind/Gate 1-9+8D) without writing files')
    ap.add_argument('--bump', choices=['none', 'patch', 'minor'], default='none', help='Bump APP_VERSION before building')
    ap.add_argument('--skip-masks', action='store_true', help='Skip regenerating assets/sprite_masks.js')
    ap.add_argument('--skip-previews', action='store_true', help='Skip regenerating lobby preview JPGs')
    ap.add_argument('--skip-grounding', action='store_true', help='Skip surface_grounding audit')
    ap.add_argument('--skip-validate', action='store_true', help='Skip full validate_levels.py Gate 1-9 + 8D check')
    ap.add_argument('--skip-minitool', action='store_true', help='Skip building Xiaohongshu WebP offline ZIP')
    args = ap.parse_args()

    if args.verify_only:
        run_verify_only()
        return

    ver = bump_version(args.bump)
    if not args.skip_masks:
        run_step('1/5 Regenerate Offline Sprite Masks', ['python3', 'scripts/gen_sprite_masks.py'])
    if not args.skip_previews:
        run_step('2/5 Refresh Lobby 1:1 Before-Previews', ['python3', 'scripts/gen_lobby_previews.py'])
    if not args.skip_grounding:
        run_step('3/5 Audit 2.5D Surface Grounding', ['python3', 'scripts/surface_grounding.py', 'audit', '--all-configured'])
    if not args.skip_validate:
        run_step('4/5 Full Gate 1-9 + 8D Level Validation', ['python3', 'scripts/validate_levels.py'])
    if not args.skip_minitool:
        run_step('5/5 Build Xiaohongshu HD WebP Offline Package (<= 10 MiB)', ['python3', 'scripts/build_minitool.py'])

    print(f'\n[ALL GREEN] Release prep finished for {ver}. Ready for on-demand Git push / XHS upload!')


if __name__ == '__main__':
    main()
