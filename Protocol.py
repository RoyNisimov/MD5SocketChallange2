import socket
import json

class Protocol:
    REQUEST_WORK = "REQUEST_WORK"
    HELLO = "HELLO"
    WELCOME = "WELCOME"
    WORK = "WORK"
    DONE = "DONE"
    FOUND = "FOUND"
    STOP = "STOP"
    NO_MORE_WORK = "NO_MORE_WORK"
    REGISTER = "REGISTER"
    REGISTERED = "REGISTERED"
    LOGIN = "LOGIN"
    LOGIN_OK = "LOGIN_OK"
    ERROR_VERSION = "UNSUPPORTED_VERSION"
    ERROR_REGISTRATION = "ERROR_REGISTRATION"
    ERROR_BAD_LOGIN = "BAD_LOGIN"
    ERROR = "ERROR"

    def __init__(self):
        self.version = 2
        self.soc: socket.socket = None
        self.buffer = b""
        self.logged_in = False
        self.user_id = ""
        self.is_admin = False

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

    def send_done(self, checked: int, job_id: str):
        d = {"version": self.version,
             "type": Protocol.DONE,
             "job_id": job_id,
             "checked": checked
        }
        self.send_message_dict(d)

    def send_found(self, number: int, job_id: str, calculated_hash: str):
        d = {"version": self.version,
             "type": Protocol.FOUND,
             "job_id": job_id,
             "number": number,
             "calculated_hash": calculated_hash
             }
        self.send_message_dict(d)

    def send_error(self, code: str, msg: str):
        d = {
            "version": self.version,
            "type": Protocol.ERROR,
            "code": code,
            "message": msg

        }
        self.send_message_dict(d)

    def send_register(self, username: str, passwd: str):
        d = {
            "version": self.version,
            "type": Protocol.REGISTER,
            "username": username,
            "password": passwd
        }
        self.send_message_dict(d)

    def send_register_ok(self):
        d = {
            "version": self.version,
            "type": Protocol.REGISTERED
        }
        self.send_message_dict(d)

    def send_login_ok(self):
        d = {
            "version": self.version,
            "type": Protocol.LOGIN_OK
        }
        self.send_message_dict(d)

    def send_login(self, username: str, passwd: str):
        d = {
            "version": self.version,
            "type": Protocol.LOGIN,
            "username": username,
            "password": passwd
        }
        self.send_message_dict(d)

    def send_stop(self, num: int):
        d = {
            "version": self.version,
            "type": Protocol.STOP,
            "number": num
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

    def send_no_more_work(self):
        d = {
            "version": self.version,
            "type": Protocol.NO_MORE_WORK,
        }

    def send_message(self, message: bytes):
        assert self.soc is not None
        try:
            self.soc.sendall(message+b"\n")
        except Exception as e:
            print(e)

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
        return djson

    def close(self):
        try:
            self.soc.close()
        except Exception as e:
            print(e)