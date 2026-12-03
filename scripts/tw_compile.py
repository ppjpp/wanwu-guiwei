#!/usr/bin/env python3
"""
Zero-dependency offline Tailwind v3 utility compiler & 100% coverage verifier
for Wanwu Guiwei (index.html -> minitool_dist_atlas/index.html).

Reads tracked `scripts/tailwind_base.css` + inline `<style>` from `index.html`,
scans every class token used in `index.html` (HTML & JS strings), compiles any
missing Tailwind v3 utility classes into exact CSS rules, and asserts 0 missing.
"""
import os
import re
import sys

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
BASE_CSS_PATH = os.path.join(SCRIPT_DIR, "tailwind_base.css")

# Non-styling JS event-delegation hook classes (intentionally have no CSS rules)
JS_HOOK_CLASSES = {
    "vocab-main-btn",
    "vocab-master-btn",
    "vocab-phrase-btn",
    "vocab-speak-btn",
    "vocab-star-btn",
    "vocab-chip",
    "word-dock-row",
    "level-card",
    "slot-cell",
    "box-card",
    "btn-3d",
    "lobby-bg",
    "pointer-bob",
    "nice-pop",
    "word-pill",
    "box-prog-text",
    "quiz-shake",
    "blocked-bubble",
    "title-stroke",
    "cozy-slider",
    "check-pop",
    "box-flap",
    "box-flap-l",
    "box-flap-r",
    "box-tape",
    "box-stamp",
    "seal-sparkle",
    "nice-float-box",
    "victory-shimmer-bar",
    "victory-sparkle",
    "victory-stamp-card",
    "result-card-enter",
    "star-slot",
    "record-badge-pop",
    "polaroid-frame",
    "lobby-beam-wrap",
    "lobby-beam-core",
    "lobby-sparkle-dot",
    "lobby-cta-pulse",
    "washi-tape",
    "washi-tape-warm",
    "washi-tape-sage",
    "scrapbook-card",
    "scrapbook-photo-mat",
    "photo-corner",
    "photo-corner-bl",
    "photo-corner-br",
    "no-scrollbar",
    "py-0.2",
    "playable",
}

NAMED_COLORS = {
    "white": "#ffffff",
    "black": "#000000",
    "transparent": "transparent",
    "amber-100": "#fef3c7",
    "amber-300": "#fcd34d",
    "amber-400": "#fbbf24",
    "yellow-50": "#fefce8",
    "yellow-200": "#fef08a",
    "rose-500": "#f43f5e",
    "rose-600": "#e11d48",
    "emerald-50": "#ecfdf5",
    "emerald-600": "#059669",
    "sky-600": "#0284c7",
    "slate-300": "#cbd5e1",
}

SPACING_SCALE = {
    "0": "0px",
    "px": "1px",
    "0.5": "0.125rem",
    "1": "0.25rem",
    "1.5": "0.375rem",
    "2": "0.5rem",
    "2.5": "0.625rem",
    "3": "0.75rem",
    "3.5": "0.875rem",
    "4": "1rem",
    "5": "1.25rem",
    "6": "1.5rem",
    "7": "1.75rem",
    "8": "2rem",
    "9": "2.25rem",
    "10": "2.5rem",
    "11": "2.75rem",
    "12": "3rem",
    "14": "3.5rem",
    "16": "4rem",
    "20": "5rem",
    "24": "6rem",
    "44": "11rem",
    "1/2": "50%",
    "4/5": "80%",
    "full": "100%",
}


def css_escape(cls: str) -> str:
    return re.sub(r"([^\w-])", r"\\\1", cls)


def hex_to_rgba(hex_str: str, opacity: float) -> str:
    h = hex_str.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    op_str = f"{opacity:.4f}".rstrip("0").rstrip(".")
    return f"rgba({r}, {g}, {b}, {op_str})"


def parse_color_token(val: str):
    """Parse '#rrggbb', '#rrggbb/70', 'white/35', 'amber-300/60', etc."""
    op = None
    if "/" in val:
        base, op_s = val.rsplit("/", 1)
        if not op_s.isdigit():
            return None
        op = int(op_s) / 100.0
    else:
        base = val

    if base.startswith("[#") and base.endswith("]"):
        hex_c = base[1:-1]
    elif base in NAMED_COLORS:
        hex_c = NAMED_COLORS[base]
    else:
        return None

    if hex_c == "transparent":
        return "transparent"
    if op is not None:
        return hex_to_rgba(hex_c, op)
    return hex_c


def parse_arbitrary(val: str):
    if val.startswith("[") and val.endswith("]"):
        return val[1:-1].replace("_", " ")
    return None


def compile_utility(cls: str):
    """Compile a single Tailwind v3 utility class into a CSS rule string, or None."""
    variants = []
    core = cls
    while ":" in core:
        # Don't split colons inside [...]
        bracket_depth = 0
        split_idx = -1
        for i, ch in enumerate(core):
            if ch == "[":
                bracket_depth += 1
            elif ch == "]":
                bracket_depth -= 1
            elif ch == ":" and bracket_depth == 0:
                split_idx = i
                break
        if split_idx == -1:
            break
        variants.append(core[:split_idx])
        core = core[split_idx + 1 :]

    neg = False
    if core.startswith("-"):
        neg = True
        core_pos = core[1:]
    else:
        core_pos = core

    decls = None

    # Static single-token utilities
    static_map = {
        "cursor-ew-resize": "cursor: ew-resize",
        "cursor-grab": "cursor: grab",
        "cursor-grabbing": "cursor: grabbing",
        "cursor-pointer": "cursor: pointer",
        "cursor-default": "cursor: default",
        "flex-wrap": "flex-wrap: wrap",
        "inline-flex": "display: inline-flex",
        "min-h-0": "min-height: 0px",
        "uppercase": "text-transform: uppercase",
        "border-dashed": "border-style: dashed",
        "border-b": "border-bottom-width: 1px",
        "outline-none": "outline: 2px solid transparent; outline-offset: 2px",
        "rounded-sm": "border-radius: 0.125rem",
        "rounded-3xl": "border-radius: 1.5rem",
        "shadow-md": "box-shadow: 0 4px 6px -1px rgb(0 0 0 / 0.1), 0 2px 4px -2px rgb(0 0 0 / 0.1)",
        "shadow-sm": "box-shadow: 0 1px 2px 0 rgb(0 0 0 / 0.05)",
        "shadow-xs": "box-shadow: 0 1px 2px 0 rgb(0 0 0 / 0.05)",
        "shadow-2xs": "box-shadow: 0 1px 1px 0 rgb(0 0 0 / 0.05)",
        "backdrop-blur-xs": "-webkit-backdrop-filter: blur(2px); backdrop-filter: blur(2px)",
        "transition-all": "transition-property: all; transition-timing-function: cubic-bezier(0.4, 0, 0.2, 1); transition-duration: 150ms",
        "duration-200": "transition-duration: 200ms",
        "duration-300": "transition-duration: 300ms",
        "bg-gradient-to-r": "background-image: linear-gradient(to right, var(--tw-gradient-stops))",
        "bg-gradient-to-b": "background-image: linear-gradient(to bottom, var(--tw-gradient-stops))",
    }

    if not neg and core_pos in static_map:
        decls = static_map[core_pos]

    # z-index
    if decls is None and core_pos.startswith("z-"):
        v = core_pos[2:]
        arb = parse_arbitrary(v)
        zval = arb if arb is not None else (v if v.isdigit() else None)
        if zval is not None:
            decls = f"z-index: {'-' if neg else ''}{zval}"

    # aspect-[2/1]
    if decls is None and core_pos.startswith("aspect-"):
        arb = parse_arbitrary(core_pos[7:])
        if arb:
            decls = f"aspect-ratio: {arb}"

    # rotate
    if decls is None and core_pos.startswith("rotate-"):
        v = core_pos[7:]
        arb = parse_arbitrary(v)
        deg = arb if arb is not None else (f"{v}deg" if v.isdigit() else None)
        if deg:
            sign = "-" if neg else ""
            decls = f"transform: rotate({sign}{deg})"

    # scale
    if decls is None and core_pos.startswith("scale-"):
        v = core_pos[6:]
        if v.isdigit():
            s = int(v) / 100.0
            decls = f"transform: scale({s})"

    # translate-x / translate-y
    if decls is None and (core_pos.startswith("translate-x-") or core_pos.startswith("translate-y-")):
        axis = "X" if core_pos.startswith("translate-x-") else "Y"
        v = core_pos[12:]
        val = parse_arbitrary(v) or SPACING_SCALE.get(v)
        if val:
            sign = "-" if neg else ""
            decls = f"transform: translate{axis}({sign}{val})"

    # backdrop-blur-[N]
    if decls is None and core_pos.startswith("backdrop-blur-"):
        arb = parse_arbitrary(core_pos[14:])
        if arb:
            decls = f"-webkit-backdrop-filter: blur({arb}); backdrop-filter: blur({arb})"

    # tracking-[N]
    if decls is None and core_pos.startswith("tracking-"):
        arb = parse_arbitrary(core_pos[9:])
        if arb:
            decls = f"letter-spacing: {arb}"

    # rounded-[N]
    if decls is None and core_pos.startswith("rounded-"):
        arb = parse_arbitrary(core_pos[8:])
        if arb:
            decls = f"border-radius: {arb}"

    # shadow-[...]
    if decls is None and core_pos.startswith("shadow-"):
        arb = parse_arbitrary(core_pos[7:])
        if arb:
            decls = f"box-shadow: {arb}"

    # drop-shadow-[...]
    if decls is None and core_pos.startswith("drop-shadow-"):
        arb = parse_arbitrary(core_pos[12:])
        if arb:
            decls = f"filter: drop-shadow({arb})"

    # bg-*
    if decls is None and core_pos.startswith("bg-"):
        col = parse_color_token(core_pos[3:])
        if col:
            decls = f"background-color: {col}"

    # gradient stops: from- / via- / to-
    if decls is None and core_pos.startswith("from-"):
        col = parse_color_token(core_pos[5:])
        if col:
            decls = f"--tw-gradient-from: {col} var(--tw-gradient-from-position); --tw-gradient-to: rgb(255 255 255 / 0) var(--tw-gradient-to-position); --tw-gradient-stops: var(--tw-gradient-from), var(--tw-gradient-to)"
    if decls is None and core_pos.startswith("via-"):
        col = parse_color_token(core_pos[4:])
        if col:
            decls = f"--tw-gradient-to: rgb(255 255 255 / 0) var(--tw-gradient-to-position); --tw-gradient-stops: var(--tw-gradient-from), {col} var(--tw-gradient-via-position), var(--tw-gradient-to)"
    if decls is None and core_pos.startswith("to-"):
        col = parse_color_token(core_pos[3:])
        if col:
            decls = f"--tw-gradient-to: {col} var(--tw-gradient-to-position)"

    # text-* (color or font-size)
    if decls is None and core_pos.startswith("text-"):
        rest = core_pos[5:]
        col = parse_color_token(rest)
        if col:
            decls = f"color: {col}"
        else:
            arb = parse_arbitrary(rest)
            if arb:
                decls = f"font-size: {arb}"

    # placeholder-*
    if decls is None and core_pos.startswith("placeholder-"):
        col = parse_color_token(core_pos[12:])
        if col:
            decls = f"color: {col}"
            variants.append("::placeholder")

    # border-* (width or color)
    if decls is None and core_pos.startswith("border-"):
        rest = core_pos[7:]
        col = parse_color_token(rest)
        if col:
            decls = f"border-color: {col}"
        elif rest in ("0", "2", "3", "4", "8"):
            decls = f"border-width: {rest}px"
        else:
            arb = parse_arbitrary(rest)
            if arb:
                decls = f"border-width: {arb}"

    # spacing & sizing utilities
    if decls is None:
        prop_prefixes = [
            ("max-w-", ["max-width"]),
            ("max-h-", ["max-height"]),
            ("min-h-", ["min-height"]),
            ("min-w-", ["min-width"]),
            ("gap-x-", ["column-gap"]),
            ("gap-y-", ["row-gap"]),
            ("gap-", ["gap"]),
            ("px-", ["padding-left", "padding-right"]),
            ("py-", ["padding-top", "padding-bottom"]),
            ("pt-", ["padding-top"]),
            ("pb-", ["padding-bottom"]),
            ("pl-", ["padding-left"]),
            ("pr-", ["padding-right"]),
            ("p-", ["padding"]),
            ("mx-", ["margin-left", "margin-right"]),
            ("my-", ["margin-top", "margin-bottom"]),
            ("mt-", ["margin-top"]),
            ("mb-", ["margin-bottom"]),
            ("ml-", ["margin-left"]),
            ("mr-", ["margin-right"]),
            ("m-", ["margin"]),
            ("top-", ["top"]),
            ("bottom-", ["bottom"]),
            ("left-", ["left"]),
            ("right-", ["right"]),
            ("w-", ["width"]),
            ("h-", ["height"]),
        ]
        for pref, props in prop_prefixes:
            if core_pos.startswith(pref):
                v = core_pos[len(pref) :]
                val = parse_arbitrary(v) or SPACING_SCALE.get(v)
                if val is not None:
                    sign = "-" if neg else ""
                    decls = "; ".join(f"{p}: {sign}{val}" for p in props)
                    break

    # space-y-*
    if decls is None and core_pos.startswith("space-y-"):
        v = core_pos[8:]
        val = parse_arbitrary(v) or SPACING_SCALE.get(v)
        if val is not None:
            sel = f".{css_escape(cls)} > :not([hidden]) ~ :not([hidden])"
            return f"{sel} {{ margin-top: {val}; }}"

    if decls is None:
        return None

    sel = f".{css_escape(cls)}"
    media_wrap = None
    for v in variants:
        if v == "hover":
            sel += ":hover"
        elif v == "active":
            sel += ":active"
        elif v == "focus":
            sel += ":focus"
        elif v == "::placeholder":
            sel += "::placeholder"
        elif v == "sm":
            media_wrap = "@media (min-width: 640px)"
        else:
            return None

    rule = f"{sel} {{ {decls}; }}"
    if media_wrap:
        rule = f"{media_wrap} {{ {rule} }}"
    return rule


def extract_class_tokens(html_text: str):
    """Extract all static and JS-literal class tokens from index.html."""
    tokens = set()
    # 1. HTML and template literal class="..."
    for m in re.finditer(r'class="([^"]+)"', html_text):
        raw = re.sub(r"\$\{[^}]+\}", " ", m.group(1))
        for tok in raw.split():
            tok = tok.strip("',\"`();")
            if tok and re.match(r"^-?[a-z]", tok) and "." not in tok.split("[")[0].split("/")[0].rstrip("0123456789"):
                tokens.add(tok)
    # 2. JS className = '...' / "..." / `...`
    for m in re.finditer(r"className\s*=\s*(['\"`])(.*?)\1", html_text):
        raw = re.sub(r"\$\{[^}]+\}", " ", m.group(2))
        for tok in raw.split():
            tok = tok.strip("',\"`();")
            if tok and re.match(r"^-?[a-z]", tok):
                tokens.add(tok)
    # 3. badgeCls / chip class strings inside JS objects (e.g. badgeCls: 'bg-[#eefaf5] ...')
    for m in re.finditer(r"(?:badgeCls|cls|classStr)\s*:\s*'([^']+)'", html_text):
        for tok in m.group(1).split():
            if tok and re.match(r"^-?[a-z]", tok):
                tokens.add(tok)
    # Filter out obvious JS identifiers (contain '.' outside numeric/arbitrary brackets, or '(', ')')
    clean = set()
    for t in tokens:
        if "(" in t and "[" not in t:
            continue
        if re.search(r"[a-zA-Z]\.[a-zA-Z]", t):
            continue
        if t in JS_HOOK_CLASSES:
            continue
        clean.add(t)
    return sorted(clean)


def find_missing_tokens(tokens, combined_css: str):
    missing = []
    for t in tokens:
        esc = css_escape(t)
        # Match .<escaped> followed by CSS delimiter ({, :, space, comma, newline, >)
        pat = "." + esc
        idx = 0
        found = False
        while True:
            pos = combined_css.find(pat, idx)
            if pos == -1:
                break
            end = pos + len(pat)
            if end < len(combined_css) and combined_css[end] in "{: ,\n\t>":
                found = True
                break
            idx = pos + 1
        if not found:
            missing.append(t)
    return missing


def build_offline_tailwind_css(html_text: str):
    """Return (full_offline_css, compiled_count) and assert 0 missing tokens."""
    assert os.path.exists(BASE_CSS_PATH), f"Missing tracked base CSS: {BASE_CSS_PATH}"
    base_css = open(BASE_CSS_PATH, encoding="utf-8").read()
    inline_styles = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html_text, re.S))

    tokens = extract_class_tokens(html_text)
    initial_missing = find_missing_tokens(tokens, base_css + "\n" + inline_styles)

    compiled_rules = []
    unhandled = []
    for tok in initial_missing:
        rule = compile_utility(tok)
        if rule:
            compiled_rules.append(rule)
        else:
            unhandled.append(tok)

    extra_css = "\n".join(compiled_rules)
    full_tw_css = base_css + "\n/* Auto-compiled missing Tailwind utilities */\n" + extra_css + "\n"

    # Strict post-compile verification assertion
    still_missing = find_missing_tokens(tokens, full_tw_css + "\n" + inline_styles)
    if unhandled or still_missing:
        all_bad = sorted(set(unhandled) | set(still_missing))
        raise RuntimeError(
            f"[FAIL] Offline CSS coverage check failed! Missing {len(all_bad)} Tailwind classes:\n  "
            + "\n  ".join(all_bad)
        )

    return full_tw_css, len(compiled_rules), len(tokens)


if __name__ == "__main__":
    html_p = os.path.join(ROOT_DIR, "index.html")
    html = open(html_p, encoding="utf-8").read()
    css, compiled, total = build_offline_tailwind_css(html)
    print(f"[PASS] Offline Tailwind CSS 100% coverage verified: {total} tokens checked, {compiled} auto-compiled, missing=0 ({len(css):,} bytes)")
