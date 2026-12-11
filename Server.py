import socket
import json
import threading
from Protocol import Protocol
from hashlib import md5
import random

from database import Database


class Server:


    def __init__(self, server_name: str):
        try:
            with open("server_config.json", "r") as f:
                conf = f.read()
            conf = json.loads(conf)
            self.port = conf["port"]
            print(f"Spinning up server on 127.0.0.1 on port {self.port}")
            self.soc = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            self.soc.bind(("0.0.0.0", self.port))
            self.soc.listen()

            self.db_path = conf["db_path"]

            self.start = conf["search_start"]
            self.end = conf["search_end"]
            self.chunk_size = conf["chunk_size"]
            self.current = self.start
            self.job_id_counter = 0
            self.protocols = []
            self.algorithm = "md5"

            self.target_hash = conf["target_hash"]
            self.found = False

            self.server_name = server_name
            while True:
                conn, address = self.soc.accept()
                c_thread = threading.Thread(target=self.handle_client, args=[conn])
                c_thread.start()
        except Exception as e:
            print(e)
        finally:
            self.soc.close()

    def handle_client(self, connection: socket.socket):
        protocol = Protocol()
        self.protocols.append(protocol)
        protocol.set_socket(connection)
        while True:
            msg = protocol.recv_message()
            try:

                if msg["version"] != protocol.version:
                    protocol.send_error(Protocol.ERROR_VERSION, f"Version is {protocol.version}")
                    continue
                self.handle_message(protocol, msg)
            except Exception as e:
                print(e)

    def handle_message(self, protocol: Protocol, message: dict):
        try:
            if message["type"] == Protocol.HELLO:
                # send Welcome
                print(f"Welcoming client {message["client_name"]}")
                protocol.send_welcome(self.server_name, self.algorithm, self.target_hash)

            if message["type"] == Protocol.REGISTER:
                if 3 <= len(message["username"]) <= 20 and len(message["password"]) >= 6:
                    with Database(self.db_path) as db:
                        r = db.register(message["username"], message["password"])
                    if r is None:
                        protocol.send_error(Protocol.ERROR_REGISTRATION, msg="Registration failed")
                    else:
                        protocol.send_register_ok()
                else:
                    protocol.send_error(Protocol.ERROR_REGISTRATION, msg="Registration failed")

            if message["type"] == Protocol.LOGIN:
                with Database(self.db_path) as db:
                    r = db.log_in(message["username"], message["password"])
                if r is None:
                    protocol.send_error(Protocol.ERROR_BAD_LOGIN, msg="BAD LOGIN")
                else:
                    protocol.logged_in = True
                    protocol.user_id = r["user_id"]
                    protocol.is_admin = r["is_admin"]
                    protocol.send_login_ok()

            if message["type"] == Protocol.REQUEST_WORK:
                if not protocol.logged_in:
                    return
                if self.found:
                    protocol.send_no_more_work()
                else:
                    s = self.current
                    e = self.current + self.chunk_size
                    if e > self.end: e = self.end
                    protocol.send_work("job-"+str(self.job_id_counter), s, e, self.target_hash)
                    self.job_id_counter += 1
                    self.current = e

            if message["type"] == Protocol.FOUND:
                if not protocol.logged_in:
                    return
                h = md5(str(message["number"]).encode("utf-8")).hexdigest()
                if h == self.target_hash:
                    print(f"FOUND! {h}, {message["number"]}")
                    self.found = True
                    for p in self.protocols:
                        p.send_stop(message["number"])
        except Exception:
            protocol.send_error(Protocol.ERROR, msg="Handling failed")







if __name__ == '__main__':
    s = Server("Server67")

