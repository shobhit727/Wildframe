"""Make flame graphs that do not mislead from py-spy `-f raw` recordings.

    python benchmarks/flame.py <dir>      # <name>.txt -> <name>.folded.gz, <name>.svg, <name>.top.txt

Three things py-spy shows that are not request cost, and what is done about them:
an idle thread-pool worker and the event loop waiting in select() are counted as
busy (dropped, and their share is written in the graph's title); SQLAlchemy runs its
work in a greenlet, which appears as a stack of its own (grouped under one label).
"""

import collections
import gzip
import html
import re
import sys
import zlib
from pathlib import Path

# Where time goes: the deepest frame that belongs to a known part decides, so the
# server's start frames at the bottom of every stack do not count as framework.
PARTS = [
    ("password hashing and tokens", r"\((?:jwt|bcrypt|cryptography)/|verify_password"),
    ("database", r"\((?:sqlalchemy|asyncpg)/"),
    ("calls to other services", r"\((?:httpx|httpcore|h11)/"),
    ("Redis", r"\(redis/"),
    ("Kafka", r"\(aiokafka/"),
    ("web framework", r"\((?:starlette|fastapi|anyio|pydantic)/"),
    ("logging and metrics", r"\((?:logging|prometheus_client)/|wildframe_observability/(?:logging|metrics)"),
    ("Wildframe code", r"\(app/|wildframe"),
    ("server and event loop", r"\((?:uvicorn|asyncio)/|uvicorn"),
]
IDLE = ("_worker (concurrent/futures/thread.py", "EpollSelector.select (selectors.py")
WIDTH, ROW = 1600, 16


def short(frame):
    """Drop machine paths: keep the path inside site-packages, the stdlib or the service."""
    return re.sub(r"\((?:/[^)]*?/(?:site-packages|python3\.\d+|wildframe|speed)/)", "(", frame)


def read(path):
    stacks, idle, total = collections.Counter(), 0, 0
    for line in path.read_text().splitlines():
        stack, count = line.rsplit(" ", 1)
        frames = [short(f) for f in stack.split(";")]
        total += int(count)
        if frames[-1].startswith(IDLE):
            idle += int(count)
            continue
        if not frames[0].startswith("_run_module_as_main"):
            frames.insert(0, "[separate stack: SQLAlchemy greenlet or thread]")
        stacks[";".join(frames)] += int(count)
    return stacks, idle, total


def render(stacks, title, path):
    root = {}
    for stack, count in stacks.items():
        level = root
        for frame in stack.split(";"):
            node = level.setdefault(frame, [0, {}])
            node[0] += count
            level = node[1]
    total = sum(n[0] for n in root.values())
    boxes = []

    def walk(level, x, depth):
        for name, (count, children) in sorted(level.items()):
            width = count / total * WIDTH
            if width >= 1.6:  # too thin to read or point at: not drawn
                boxes.append((depth, x, width, name, count))
                walk(children, x, depth + 1)
            x += width

    walk(root, 0.0, 0)
    height = (max(b[0] for b in boxes) + 1) * ROW + 40
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" viewBox="0 0 {WIDTH} {height}" font-family="monospace" font-size="11">',
           '<rect width="100%" height="100%" fill="#fff"/>',
           f'<text x="8" y="20" font-size="15">{html.escape(title)}</text>']  # fmt: skip
    for depth, x, width, name, count in boxes:
        y = height - (depth + 1) * ROW
        seed = zlib.crc32(name.split(" (")[0].encode())
        fill = f"rgb({215 + seed % 40},{80 + seed // 40 % 120},{seed // 4800 % 60})"
        if "/app/" in name or "(app/" in name or "wildframe" in name:
            fill = f"rgb({60 + seed % 40},{140 + seed // 40 % 60},{200 + seed // 4800 % 40})"
        label = html.escape(name[: int((width - 6) / 6.6)]) if width > 30 else ""
        out.append(f'<g><title>{html.escape(name)}: {count} samples, {count / total:.1%}</title>'
                   f'<rect x="{x:.1f}" y="{y}" width="{width - 0.5:.1f}" height="{ROW - 1}" fill="{fill}"/>'
                   f'<text x="{x + 3:.1f}" y="{y + 11}">{label}</text></g>')  # fmt: skip
    path.write_text("\n".join(out) + "\n</svg>\n")


def top(stacks, limit=25):
    total = sum(stacks.values())
    own, inclusive = collections.Counter(), collections.Counter()
    for stack, count in stacks.items():
        frames = stack.split(";")
        own[frames[-1]] += count
        for frame in set(frames):
            inclusive[frame] += count
    parts = collections.Counter()
    for stack, count in stacks.items():
        name = "other"
        for frame in reversed(stack.split(";")):
            found = next((n for n, pattern in PARTS if re.search(pattern, frame)), None)
            # asyncio is where work is carried out, not who asked for it.
            if found and (found != "server and event loop" or name == "other"):
                name = found
                if found != "server and event loop":
                    break
        parts[name] += count
    rows = [f"busy samples: {total}", "", "share  part (deepest known frame)"]
    rows += [f"{c / total:6.1%}  {n}" for n, c in parts.most_common()]
    rows += ["", "self %  frame"]
    rows += [f"{c / total:6.1%}  {f}" for f, c in own.most_common(limit)]
    rows += ["", "inclusive %  frame (this checkout's code only)"]
    ours = [(f, c) for f, c in inclusive.most_common() if "(app/" in f or "wildframe" in f]
    rows += [f"{c / total:6.1%}  {f}" for f, c in ours[:limit]]
    return "\n".join(rows) + "\n"


def main(folder):
    for path in sorted(Path(folder).glob("*.txt")):
        if path.name.endswith(".top.txt"):
            continue
        stacks, idle, total = read(path)
        name = path.stem
        title = f"{name}: busy samples only ({total - idle} of {total}; {idle / total:.0%} idle wait removed). Blue: Wildframe code."
        render(stacks, title, path.with_suffix(".svg"))
        folded = "".join(f"{s} {c}\n" for s, c in sorted(stacks.items()))
        path.with_suffix(".folded.gz").write_bytes(gzip.compress(folded.encode(), 9, mtime=0))
        path.with_suffix(".top.txt").write_text(top(stacks))
        print(name, f"{total - idle}/{total} busy")


if __name__ == "__main__":
    main(sys.argv[1])
