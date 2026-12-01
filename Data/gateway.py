"""Forward HTTPS for one workstation to the dashboard's loopback SSH tunnel."""

import argparse
import asyncio
from ipaddress import IPv4Address
from pathlib import Path
import ssl


async def relay(reader, writer):
    while data := await asyncio.wait_for(reader.read(65_536), timeout=180):
        writer.write(data)
        await writer.drain()


async def serve(args):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(certfile=args.certificate, keyfile=args.key)

    async def connection(client, reply):
        backend = None
        tasks = []
        try:
            peer = reply.get_extra_info("peername")
            if not peer or peer[0] != str(args.allow):
                return
            upstream, backend = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", args.upstream_port), timeout=8
            )
            tasks = [
                asyncio.create_task(relay(client, backend)),
                asyncio.create_task(relay(upstream, reply)),
            ]
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        except (OSError, asyncio.TimeoutError):
            pass
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if backend is not None:
                backend.close()
            reply.close()

    server = await asyncio.start_server(
        connection, str(args.bind), args.port, ssl=context, ssl_handshake_timeout=5
    )
    async with server:
        await server.serve_forever()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bind", required=True, type=IPv4Address)
    parser.add_argument("--allow", required=True, type=IPv4Address)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--upstream-port", required=True, type=int)
    parser.add_argument("--certificate", required=True, type=Path)
    parser.add_argument("--key", required=True, type=Path)
    asyncio.run(serve(parser.parse_args()))


if __name__ == "__main__":
    main()
