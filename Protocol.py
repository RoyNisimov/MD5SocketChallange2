import socket
import json

class Protocol:
    REQUEST_WORK = "REQUEST_WORK"
    HELLO = "HELLO"
    WELCOME = "WELCOME"
    WORK = "WORK"


    def __init__(self):
        self.version = 1
        self.soc: socket.socket = None
        self.buffer = b""

    def set_socket(self, soc: socket.socket):
        self.soc = soc

    def send_hello(self, dest: tuple[str, int], client_name: str, processes: int):
        d = {
            "version": self.version,
            "type": Protocol.HELLO,
            "client_name": client_name,
            "processes": processes
        }
        try:
            self.soc = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.soc.connect(dest)
        except Exception as e:
            print(e)
            return
        self.send_message_dict(d)

    def request_work(self):
        d = {
            "version": self.version,
            "type": Protocol.REQUEST_WORK,
        }
        self.send_message_dict(d)

    def send_work(self, job_id: str, start: int, end: int, target_hash: str):
        d = {
            "version": self.version,
            "type": Protocol.WORK,
            "job_id": job_id,
            "start": start,
            "end": end,
            "target_hash": target_hash,
            "lease_seconds": 60
        }
        self.send_message_dict(d)

    def send_welcome(self, server_name: str, algorithm: str, target_hash: str):
        d = {
            "version": self.version,
            "type": Protocol.WELCOME,
            "server_name": server_name,
            "algorithm": algorithm,
            "target_hash": target_hash
        }
        self.send_message_dict(d)

    def send_message(self, message: bytes):
        assert self.soc is not None
        self.soc.sendall(message+b"\n")

    def send_message_dict(self, d):
        str_json = json.dumps(d)
        enc_json = str_json.encode("utf-8")
        self.send_message(enc_json)

    def recv_message(self):
        assert self.soc is not None
        while b"\n" not in self.buffer:
            self.buffer += self.soc.recv(4096)
        splitted_buffer = self.buffer.split(b"\n")
        msg = splitted_buffer[0]
        self.buffer = b"\n".join(splitted_buffer[1:])
        djson = json.loads(msg.decode())
        if djson["version"] != self.version: return {"type" : "WRONG_VERSION"}
        return djson
