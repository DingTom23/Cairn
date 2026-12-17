"""Run CLI calls sequentially inside an isolated, reusable MCP project process."""

import asyncio
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys


class ProjectWorker:
    def __init__(self, root: Path):
        self.root = root
        self.lock = asyncio.Lock()
        self.process = None

    async def close(self):
        process, self.process = self.process, None
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            # Drain a partially buffered large response before waiting for pipe shutdown.
            await process.stdout.read()
            await process.wait()

    async def run(self, argv):
        async with self.lock:
            if not self.root.is_dir():
                raise FileNotFoundError(self.root)
            if self.process is None or self.process.returncode is not None:
                self.process = await asyncio.create_subprocess_exec(
                    sys.executable, "-I", str(Path(__file__).resolve()), str(self.root),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                )
            process = self.process
            try:
                process.stdin.write(json.dumps(argv).encode("ascii") + b"\n")
                await process.stdin.drain()
                # A full list or brief can exceed asyncio's line length limit.
                size = int(await process.stdout.readline())
                return json.loads(await process.stdout.readexactly(size))
            except BaseException:
                # A cancelled or failed request must not leave a reply for the next caller.
                await self.close()
                raise


def serve(root):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from cairn.cli import main

    for request in sys.stdin.buffer:
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            try:
                code = main(json.loads(request), default_root=root)
            except SystemExit as error:
                code = error.code
        payload = json.dumps([code, out.getvalue(), err.getvalue()], ensure_ascii=False).encode("utf-8")
        sys.stdout.buffer.write(f"{len(payload)}\n".encode("ascii") + payload)
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    serve(Path(sys.argv[1]))
