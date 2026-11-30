"""Shared test fixtures for codex app server client."""

from __future__ import annotations
import base64
import hashlib
import json
import secrets
import socket
import struct
import threading
import time
from pathlib import Path
from management_common.file_permissions import atomic_write_private_bytes
from management_common.local_ipc import rendezvous_path


class FakeAppServer:
    def __init__(
        self,
        socket_path: Path,
        *,
        initialize_delay_seconds: float = 0.0,
        disconnect_on_turn_start: bool = False,
        omit_turn_completed: bool = False,
        omit_idle_notification: bool = False,
        idle_notification_delay_seconds: float = 0.0,
        call_dynamic_tool: bool = False,
        omit_compact_completed: bool = False,
        resume_delay_seconds: float = 0.0,
        thread_start_delay_seconds: float = 0.0,
        fork_delay_seconds: float = 0.0,
        compact_start_delay_seconds: float = 0.0,
        compact_terminal_delay_seconds: float = 0.0,
        turn_start_delay_seconds: float = 0.0,
        wait_for_turn_steer: bool = False,
        terminal_goal_status: str = "",
        turn_status: str = "completed",
        turn_error: object = None,
        active_turn_id: str = "",
        complete_active_turn_on_read: bool = False,
        complete_active_turn_on_steer: bool = False,
        keep_active_after_final: bool = False,
        fork_requires_direct_turn: bool = False,
        compact_conflict_on_first_turn_start: bool = False,
        resume_reports_active_writer: bool = False,
        error_notifications: list[dict] | None = None,
        omit_final_answer: bool = False,
    ) -> None:
        self.socket_path = socket_path
        self.initialize_delay_seconds = initialize_delay_seconds
        self.disconnect_on_turn_start = disconnect_on_turn_start
        self.omit_turn_completed = omit_turn_completed
        self.omit_idle_notification = omit_idle_notification
        self.idle_notification_delay_seconds = idle_notification_delay_seconds
        self.call_dynamic_tool = call_dynamic_tool
        self.omit_compact_completed = omit_compact_completed
        self.resume_delay_seconds = resume_delay_seconds
        self.thread_start_delay_seconds = thread_start_delay_seconds
        self.fork_delay_seconds = fork_delay_seconds
        self.compact_start_delay_seconds = compact_start_delay_seconds
        self.compact_terminal_delay_seconds = compact_terminal_delay_seconds
        self.turn_start_delay_seconds = turn_start_delay_seconds
        self.wait_for_turn_steer = wait_for_turn_steer
        self.terminal_goal_status = terminal_goal_status
        self.turn_status = turn_status
        self.turn_error = turn_error
        self.active_turn_id = str(active_turn_id or "")
        self.complete_active_turn_on_read = complete_active_turn_on_read
        self.complete_active_turn_on_steer = complete_active_turn_on_steer
        self.keep_active_after_final = keep_active_after_final
        self.fork_requires_direct_turn = fork_requires_direct_turn
        self.compact_conflict_on_first_turn_start = (
            compact_conflict_on_first_turn_start
        )
        self.resume_reports_active_writer = resume_reports_active_writer
        self.error_notifications = error_notifications or []
        self.omit_final_answer = omit_final_answer
        self.turn_start_attempts = 0
        self.unmaterialized_thread_ids: set[str] = set()
        self.methods: list[str] = []
        self.requests: list[dict] = []
        self.last_turn: dict | None = None
        self.goal: dict | None = None
        self.dynamic_tool_response: dict | None = None
        self.ready = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)

    def _complete_active_turn(
        self,
        connection: socket.socket,
        thread_id: str,
    ) -> None:
        turn_id = self.active_turn_id
        if not turn_id:
            return
        final_item = {
            "id": "item-recovered-final",
            "type": "agentMessage",
            "phase": "final_answer",
            "text": "recovered finished",
        }
        self.last_turn = {
            "id": turn_id,
            "items": [final_item],
            "itemsView": "full",
            "status": "completed",
            "error": None,
        }
        self.active_turn_id = ""
        self._write(connection, {
            "method": "item/completed",
            "params": {
                "threadId": thread_id,
                "turnId": turn_id,
                "completedAtMs": 1,
                "item": final_item,
            },
        })
        self._write(connection, {
            "method": "turn/completed",
            "params": {
                "threadId": thread_id,
                "turn": self.last_turn,
            },
        })

    def start(self) -> None:
        self.thread.start()
        self.assert_ready()

    def assert_ready(self) -> None:
        if not self.ready.wait(2):
            raise RuntimeError("fake app-server did not start")

    def _read_exact(self, connection: socket.socket, size: int) -> bytes:
        data = bytearray()
        while len(data) < size:
            chunk = connection.recv(size - len(data))
            if not chunk:
                raise EOFError
            data.extend(chunk)
        return bytes(data)

    def _read_message(self, connection: socket.socket) -> dict:
        first, second = self._read_exact(connection, 2)
        length = second & 0x7F
        if length == 126:
            length = struct.unpack("!H", self._read_exact(connection, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(connection, 8))[0]
        mask = self._read_exact(connection, 4) if second & 0x80 else b""
        payload = self._read_exact(connection, length)
        if mask:
            payload = bytes(value ^ mask[index % 4] for index, value in enumerate(payload))
        if first & 0x0F == 0x8:
            raise EOFError
        return json.loads(payload.decode("utf-8"))

    def _write(self, connection: socket.socket, payload: dict) -> None:
        data = json.dumps(payload).encode("utf-8")
        if len(data) < 126:
            header = bytes((0x81, len(data)))
        elif len(data) <= 0xFFFF:
            header = bytes((0x81, 126)) + struct.pack("!H", len(data))
        else:
            header = bytes((0x81, 127)) + struct.pack("!Q", len(data))
        connection.sendall(header + data)

    def _run(self) -> None:
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        endpoint = rendezvous_path(self.socket_path)
        token = secrets.token_hex(32)
        record = {"host": "127.0.0.1", "port": server.getsockname()[1], "token": token}
        atomic_write_private_bytes(endpoint, json.dumps(record).encode())
        self.ready.set()
        connection, _ = server.accept()
        try:
            request = bytearray()
            while b"\r\n\r\n" not in request:
                chunk = connection.recv(4096)
                if not chunk:
                    raise EOFError
                request.extend(chunk)
            header_text = request.decode("iso-8859-1")
            fields = {
                key.lower(): value.strip() for key, value in
                (line.split(":", 1) for line in header_text.split("\r\n")[1:] if ":" in line)
            }
            if fields.get("authorization") != f"Bearer {token}":
                connection.sendall(b"HTTP/1.1 401 Unauthorized\r\n\r\n")
                return
            key = fields["sec-websocket-key"]
            accept = base64.b64encode(
                hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
            ).decode("ascii")
            connection.sendall((
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii"))
            while True:
                message = self._read_message(connection)
                method = str(message.get("method") or "")
                self.methods.append(method)
                self.requests.append(message)
                request_id = message.get("id")
                if method == "initialize":
                    time.sleep(self.initialize_delay_seconds)
                    self._write(connection, {"id": request_id, "result": {"userAgent": "fake"}})
                elif method == 'config/read':
                    self._write(connection, {'id': request_id, 'result': {'config': {}}})
                elif method == 'account/read':
                    self._write(connection, {'id': request_id, 'result': {'account': {'type': 'chatgpt'}}})
                elif method == "thread/resume":
                    time.sleep(self.resume_delay_seconds)
                    thread_id = message["params"]["threadId"]
                    if self.resume_reports_active_writer:
                        self._write(connection, {
                            "id": request_id,
                            "error": {
                                "message": (
                                    f"thread {thread_id} already has an active writer"
                                )
                            },
                        })
                    elif thread_id in self.unmaterialized_thread_ids:
                        self._write(connection, {
                            "id": request_id,
                            "error": {
                                "message": (
                                    "no rollout found for thread id "
                                    f"{thread_id}"
                                )
                            },
                        })
                    else:
                        self._write(connection, {"id": request_id, "result": {"thread": {"id": thread_id}}})
                elif method == "thread/inject_items":
                    self._write(connection, {"id": request_id, "result": {}})
                elif method == "thread/start":
                    time.sleep(self.thread_start_delay_seconds)
                    self._write(connection, {"id": request_id, "result": {"thread": {"id": "thread-new"}}})
                elif method == "thread/fork":
                    time.sleep(self.fork_delay_seconds)
                    if self.fork_requires_direct_turn:
                        self.unmaterialized_thread_ids.add("thread-fork")
                    self._write(connection, {"id": request_id, "result": {"thread": {"id": "thread-fork"}}})
                elif method == "thread/compact/start":
                    time.sleep(self.compact_start_delay_seconds)
                    thread_id = message["params"]["threadId"]
                    compact_turn_id = (
                        "019f0000-0000-7000-8000-000000000250"
                    )
                    if self.compact_terminal_delay_seconds:
                        self.active_turn_id = compact_turn_id
                        self._write(connection, {
                            "method": "turn/started",
                            "params": {
                                "threadId": thread_id,
                                "turn": {
                                    "id": compact_turn_id,
                                    "status": "inProgress",
                                },
                            },
                        })
                    self._write(connection, {"id": request_id, "result": {}})
                    self._write(connection, {
                        "method": "thread/tokenUsage/updated",
                        "params": {
                            "threadId": thread_id,
                            "tokenUsage": {
                                "last": {
                                    "inputTokens": 0,
                                    "cachedInputTokens": 0,
                                    "outputTokens": 0,
                                    "reasoningOutputTokens": 0,
                                    "totalTokens": 14834,
                                },
                                "total": {
                                    "inputTokens": 126563804,
                                    "cachedInputTokens": 121226496,
                                    "outputTokens": 522984,
                                    "reasoningOutputTokens": 188607,
                                    "totalTokens": 127086788,
                                },
                                "modelContextWindow": 258400,
                            },
                        },
                    })
                    if not self.omit_compact_completed:
                        self._write(connection, {"method": "thread/compacted", "params": {"threadId": thread_id}})
                    if self.compact_terminal_delay_seconds:
                        time.sleep(self.compact_terminal_delay_seconds)
                        self.active_turn_id = ""
                        self.last_turn = {
                            "id": compact_turn_id,
                            "items": [{"type": "contextCompaction"}],
                            "itemsView": "full",
                            "status": "completed",
                            "error": None,
                        }
                        self._write(connection, {
                            "method": "turn/completed",
                            "params": {
                                "threadId": thread_id,
                                "turn": self.last_turn,
                            },
                        })
                elif method == "thread/goal/get":
                    self._write(connection, {
                        "id": request_id,
                        "result": {"goal": self.goal},
                    })
                elif method == "thread/goal/set":
                    params = message["params"]
                    thread_id = params["threadId"]
                    objective = str(
                        params.get("objective")
                        or (self.goal or {}).get("objective")
                        or ""
                    )
                    status = str(
                        params.get("status")
                        or (self.goal or {}).get("status")
                        or "active"
                    )
                    self.goal = {
                        **(self.goal or {}),
                        "objective": objective,
                        "status": status,
                        "tokensUsed": int((self.goal or {}).get("tokensUsed") or 0),
                        "timeUsedSeconds": int((self.goal or {}).get("timeUsedSeconds") or 0),
                    }
                    if params.get("tokenBudget") is not None:
                        self.goal["tokenBudget"] = params["tokenBudget"]
                    goal_response = dict(self.goal)
                    if status == "active":
                        turn_id = "019f0000-0000-7000-8000-000000000299"
                        self._write(connection, {
                            "method": "turn/started",
                            "params": {
                                "threadId": thread_id,
                                "turn": {"id": turn_id, "status": "inProgress"},
                            },
                        })
                        self._write(connection, {
                            "method": "thread/tokenUsage/updated",
                            "params": {
                                "threadId": thread_id,
                                "turnId": turn_id,
                                "tokenUsage": {
                                    "last": {
                                        "inputTokens": 12,
                                        "cachedInputTokens": 2,
                                        "outputTokens": 9,
                                        "reasoningOutputTokens": 1,
                                        "totalTokens": 21,
                                    },
                                    "total": {
                                        "inputTokens": 12,
                                        "cachedInputTokens": 2,
                                        "outputTokens": 9,
                                        "reasoningOutputTokens": 1,
                                        "totalTokens": 21,
                                    },
                                    "modelContextWindow": 200000,
                                },
                            },
                        })
                        final_item = {
                            "id": "item-goal-final",
                            "type": "agentMessage",
                            "phase": "final_answer",
                            "text": "goal finished",
                        }
                        self._write(connection, {
                            "method": "item/completed",
                            "params": {
                                "threadId": thread_id,
                                "turnId": turn_id,
                                "completedAtMs": 1,
                                "item": final_item,
                            },
                        })
                        self._write(connection, {
                            "method": "turn/completed",
                            "params": {
                                "threadId": thread_id,
                                "turn": {
                                    "id": turn_id,
                                    "items": [final_item],
                                    "status": "completed",
                                },
                            },
                        })
                        self.goal = {
                            **self.goal,
                            "status": "complete",
                            "tokensUsed": 21,
                            "timeUsedSeconds": 1,
                        }
                        self._write(connection, {
                            "method": "thread/goal/updated",
                            "params": {
                                "threadId": thread_id,
                                "turnId": turn_id,
                                "goal": self.goal,
                            },
                        })
                    self._write(connection, {
                        "id": request_id,
                        "result": {"goal": goal_response},
                    })
                elif method == "thread/goal/clear":
                    thread_id = message["params"]["threadId"]
                    self.goal = None
                    self._write(connection, {"id": request_id, "result": {}})
                    self._write(connection, {
                        "method": "thread/goal/cleared",
                        "params": {"threadId": thread_id},
                    })
                elif method in {"turn/start", "review/start"}:
                    self.turn_start_attempts += 1
                    if (
                        self.compact_conflict_on_first_turn_start
                        and self.turn_start_attempts == 1
                    ):
                        self.active_turn_id = (
                            "019f0000-0000-7000-8000-000000000250"
                        )
                        self._write(connection, {
                            "id": request_id,
                            "error": {
                                "code": -32600,
                                "message": (
                                    "failed to submit turn input: "
                                    "ActiveTurnNotSteerable "
                                    "{ turn_kind: Compact }"
                                ),
                            },
                        })
                        continue
                    time.sleep(self.turn_start_delay_seconds)
                    if self.disconnect_on_turn_start:
                        connection.shutdown(socket.SHUT_RDWR)
                        connection.close()
                        return
                    thread_id = message["params"]["threadId"]
                    self.unmaterialized_thread_ids.discard(thread_id)
                    turn_id = "019f0000-0000-7000-8000-000000000201"
                    self._write(connection, {"id": request_id, "result": {"turn": {"id": turn_id, "items": [], "status": "inProgress"}}})
                    if self.wait_for_turn_steer:
                        steer_request = self._read_message(connection)
                        self.methods.append(
                            str(steer_request.get("method") or "")
                        )
                        self.requests.append(steer_request)
                        self._write(connection, {
                            "id": steer_request.get("id"),
                            "result": {"turnId": turn_id},
                        })
                    if self.call_dynamic_tool:
                        self._write(connection, {
                            "id": 9001,
                            "method": "item/tool/call",
                            "params": {
                                "arguments": {"path": "TASK.md"},
                                "callId": "call-1",
                                "threadId": thread_id,
                                "tool": "read_workspace_file",
                                "turnId": turn_id,
                            },
                        })
                        command_request = self._read_message(connection)
                        self.methods.append(
                            str(command_request.get("method") or "")
                        )
                        self.requests.append(command_request)
                        command_id = command_request.get("id")
                        self._write(connection, {
                            "id": command_id,
                            "result": {
                                "exitCode": 0,
                                "stderr": "",
                                "stdout": "{\"ok\":true}",
                            },
                        })
                        self.dynamic_tool_response = self._read_message(
                            connection
                        )
                    self._write(connection, {
                        "method": "thread/tokenUsage/updated",
                        "params": {
                            "threadId": thread_id,
                            "turnId": turn_id,
                            "tokenUsage": {
                                "last": {"inputTokens": 10, "cachedInputTokens": 2, "outputTokens": 5, "reasoningOutputTokens": 1, "totalTokens": 15},
                                "total": {"inputTokens": 100, "cachedInputTokens": 20, "outputTokens": 50, "reasoningOutputTokens": 10, "totalTokens": 150},
                                "modelContextWindow": 200000,
                            },
                        },
                    })
                    final_item = {"id": "item-final", "type": "agentMessage", "phase": "final_answer", "text": "finished"}
                    for notification in self.error_notifications:
                        self._write(connection, {
                            "method": "error",
                            "params": {
                                "threadId": thread_id,
                                "turnId": turn_id,
                                **notification,
                            },
                        })
                    completed_turn_id = (
                        "019f0000-0000-7000-8000-000000000298"
                        if self.terminal_goal_status
                        else turn_id
                    )
                    self.last_turn = {
                        "id": completed_turn_id,
                        "items": [] if self.omit_final_answer else [final_item],
                        "itemsView": "full",
                        "status": self.turn_status,
                        "error": self.turn_error,
                    }
                    if not self.omit_final_answer:
                        self._write(connection, {
                            "method": "item/completed",
                            "params": {"threadId": thread_id, "turnId": completed_turn_id, "completedAtMs": 1, "item": final_item},
                        })
                    if self.keep_active_after_final:
                        self.active_turn_id = completed_turn_id
                    if self.terminal_goal_status:
                        self.goal = {
                            "objective": "test goal",
                            "status": self.terminal_goal_status,
                        }
                        self._write(connection, {
                            "method": "thread/goal/updated",
                            "params": {"threadId": thread_id, "goal": self.goal},
                        })
                    elif self.omit_turn_completed:
                        time.sleep(self.idle_notification_delay_seconds)
                        if not self.omit_idle_notification:
                            self._write(connection, {
                                "method": "thread/status/changed",
                                "params": {"threadId": thread_id, "status": {"type": "idle"}},
                            })
                    else:
                        self._write(connection, {
                            "method": "turn/completed",
                            "params": {"threadId": thread_id, "turn": self.last_turn},
                        })
                elif method == "thread/turns/list":
                    active_turn = (
                        {
                            "id": self.active_turn_id,
                            "items": [{"type": "userMessage", "clientId": "accepted-input"}],
                            "itemsView": "summary",
                            "status": "inProgress",
                            "error": None,
                        }
                        if self.active_turn_id
                        else None
                    )
                    self._write(connection, {
                        "id": request_id,
                        "result": {
                            "data": [active_turn or self.last_turn]
                            if active_turn or self.last_turn
                            else [],
                            "nextCursor": None,
                        },
                    })
                    if active_turn and self.complete_active_turn_on_read:
                        self._complete_active_turn(connection, message["params"]["threadId"])
                elif method == "turn/steer":
                    turn_id = str(message["params"].get("expectedTurnId") or "")
                    self._write(connection, {
                        "id": request_id,
                        "result": {"turnId": turn_id},
                    })
                    if self.complete_active_turn_on_steer:
                        self._complete_active_turn(
                            connection,
                            message["params"]["threadId"],
                        )
                elif method == "thread/unsubscribe":
                    self._write(connection, {"id": request_id, "result": {"status": "unsubscribed"}})
                elif method == "turn/interrupt":
                    self._write(connection, {"id": request_id, "result": {}})
        except EOFError:
            pass
        finally:
            try:
                connection.close()
            except Exception:
                pass
            server.close()
