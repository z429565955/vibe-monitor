from __future__ import annotations

import asyncio
import threading
import unittest
from unittest.mock import AsyncMock, patch

import lark_channel.channel.channel as channel_module
import lark_channel.ws.client as ws_module
from lark_channel.channel.channel import FeishuChannel
from lark_channel.ws.client import Client as WSClient


class FeishuWebSocketLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_ws_client_reports_initial_connection_after_handshake(self) -> None:
        client = WSClient("cli_test", "secret")
        connection = object()
        observed: list[object] = []
        client._get_conn_url = lambda **_kwargs: (
            "wss://open.feishu.cn/callback/ws?device_id=device&service_id=1"
        )
        client._validate_conn_url = lambda *_args: None
        client.on_connected = lambda: observed.append(client._conn)

        with patch.object(
            ws_module.websockets,
            "connect",
            new=AsyncMock(return_value=connection),
        ), patch.object(client, "_receive_message_loop", new=AsyncMock()):
            await client._connect()
            await asyncio.sleep(0)

        self.assertEqual([connection], observed)

    async def test_channel_becomes_ready_while_blocking_ws_start_is_running(self) -> None:
        class BlockingWSClient:
            instance = None

            def __init__(self, *_args, **_kwargs) -> None:
                type(self).instance = self
                self.on_connected = lambda: None
                self.on_reconnecting = lambda: None
                self.on_reconnected = lambda: None
                self.release = threading.Event()

            def start(self) -> None:
                self.on_connected()
                self.release.wait(timeout=2)

            def stop(self) -> None:
                self.release.set()

        channel = FeishuChannel(app_id="cli_test", app_secret="secret")
        with patch.object(channel, "_ensure_bg_loop"), patch.object(
            channel, "_fetch_bot_identity_sync"
        ), patch.object(
            channel, "_build_dispatcher", return_value=object()
        ), patch.object(
            channel, "_start_keepalive_watchdog"
        ), patch.object(
            channel_module, "WSClient", BlockingWSClient
        ):
            await channel.start_background(timeout=0.5)

            self.assertTrue(channel.is_ready)
            self.assertFalse(channel._start_future.done())
            self.assertIsNotNone(BlockingWSClient.instance)
            BlockingWSClient.instance.release.set()
            await asyncio.wait_for(channel._start_future, timeout=1)

        channel.stop()

    async def test_two_real_sdk_channels_receive_independently_and_stop_separately(self) -> None:
        class Socket:
            def __init__(self):
                self.messages = asyncio.Queue()
                self.closed = False

            async def recv(self):
                return await self.messages.get()

            async def send(self, _data):
                pass

            async def close(self):
                self.closed = True

        sockets = {}
        received = {"codex": [], "approval": []}
        ready = {name: threading.Event() for name in received}
        channels = {name: FeishuChannel(app_id=name, app_secret="test") for name in received}
        errors = []

        async def connect(url, **_kwargs):
            name = "codex" if "device_id=codex" in url else "approval"
            sockets[name] = Socket()
            return sockets[name]

        async def receive(client, message):
            received[client._app_id].append(message)
            ready[client._app_id].set()

        def run(channel):
            try:
                channel.start()
            except BaseException as error:
                errors.append(error)

        threads = [threading.Thread(target=run, args=(channel,), daemon=True)
                   for channel in channels.values()]
        with patch.object(FeishuChannel, "_fetch_bot_identity_sync"), patch.object(
            FeishuChannel, "_build_dispatcher", return_value=object()
        ), patch.object(WSClient, "_get_conn_url", lambda client, **_: (
            f"wss://open.feishu.cn/callback/ws?device_id={client._app_id}&service_id=1"
        )), patch.object(ws_module.websockets, "connect", new=connect), patch.object(
            WSClient, "_handle_message", new=receive
        ):
            try:
                for thread in threads:
                    thread.start()
                for _ in range(200):
                    if all(channel.is_ready for channel in channels.values()) or errors:
                        break
                    await asyncio.sleep(0.01)
                self.assertEqual([], errors)
                self.assertTrue(all(channel.is_ready for channel in channels.values()))
                loops = [channel.ws_client._loop for channel in channels.values()]
                self.assertIsNot(loops[0], loops[1])
                for name, channel in channels.items():
                    channel.ws_client._loop.call_soon_threadsafe(sockets[name].messages.put_nowait, b"first")
                    self.assertTrue(await asyncio.to_thread(ready[name].wait, 1))
                await asyncio.to_thread(channels["codex"].stop)
                await asyncio.to_thread(threads[0].join, 1)
                self.assertFalse(threads[0].is_alive())
                self.assertTrue(loops[0].is_closed())
                self.assertTrue(sockets["codex"].closed)
                self.assertTrue(loops[1].is_running())
                ready["approval"].clear()
                loops[1].call_soon_threadsafe(sockets["approval"].messages.put_nowait, b"after-other-stop")
                self.assertTrue(await asyncio.to_thread(ready["approval"].wait, 1))
                self.assertEqual([b"first", b"after-other-stop"], received["approval"])
            finally:
                for channel in channels.values():
                    await asyncio.to_thread(channel.stop)
                for thread in threads:
                    await asyncio.to_thread(thread.join, 1)
            self.assertEqual([], errors)
            self.assertTrue(all(loop.is_closed() for loop in loops))
            self.assertTrue(all(not thread.is_alive() for thread in threads))

    async def test_failed_ws_start_closes_its_own_loop(self) -> None:
        client = WSClient("cli_test", "secret", auto_reconnect=False)
        with patch.object(client, "_connect", new=AsyncMock(side_effect=OSError("offline"))):
            with self.assertRaisesRegex(OSError, "offline"):
                await asyncio.to_thread(client.start)
        self.assertTrue(client._loop.is_closed())


if __name__ == "__main__":
    unittest.main()
