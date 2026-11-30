"""Minimal IMAP4rev1 stand-in on port 3143 (spike g): CAPABILITY, LOGIN, SELECT, NOOP, LOGOUT.

Only enough of the protocol for a client to log in and open INBOX through the
egress forward; it is a stand-in, not a mail server.
"""

from __future__ import annotations

import asyncio

USER, PASSWORD = "tester", "spike-only"


async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    writer.write(b"* OK [CAPABILITY IMAP4rev1] stand-in ready\r\n")
    authed = False
    while line := await reader.readline():
        parts = line.decode("utf-8", "replace").strip().split()
        if len(parts) < 2:  # noqa: PLR2004
            continue
        tag, cmd, args = parts[0], parts[1].upper(), parts[2:]
        if cmd == "CAPABILITY":
            writer.write(f"* CAPABILITY IMAP4rev1\r\n{tag} OK done\r\n".encode())
        elif cmd == "LOGIN":
            creds = [a.strip('"') for a in args]
            authed = creds == [USER, PASSWORD]
            writer.write(f"{tag} {'OK' if authed else 'NO'} login\r\n".encode())
        elif cmd == "SELECT" and authed:
            writer.write(
                f"* 1 EXISTS\r\n* 0 RECENT\r\n* FLAGS (\\Seen)\r\n{tag} OK [READ-WRITE] done\r\n".encode()
            )
        elif cmd == "NOOP":
            writer.write(f"{tag} OK done\r\n".encode())
        elif cmd == "LOGOUT":
            writer.write(f"* BYE\r\n{tag} OK done\r\n".encode())
            await writer.drain()
            break
        else:
            writer.write(f"{tag} BAD unsupported\r\n".encode())
        await writer.drain()
    writer.close()


async def main() -> None:
    server = await asyncio.start_server(handle, "0.0.0.0", 3143)  # noqa: S104
    await server.serve_forever()


asyncio.run(main())
