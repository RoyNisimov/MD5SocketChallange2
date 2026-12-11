import socket
import threading
from Protocol import Protocol
from md5searcher import MD5Searcher
from hashlib import md5
import os

class Client:


    LOGGING_IN = 0
    WAITING_TO_ASK = 1
    ASKED = 2
    GOT_WORK = 3
    IDLE = 4
    REGISTERING_OR_LOGGING_IN = 5

    def __init__(self, address: str, port: int, name: str):
        self.start: int = None
        self.end: int = None
        self.target_hash: str = None
        self.job_id: str = None
        self.logged_in: bool = False
        self.disconnect: bool = False
        self.stage: int = Client.LOGGING_IN
        print(f"Spinning up a client to {address}, {port}")
        self.num_of_proc = os.cpu_count()
        self.protocol = Protocol()
        self.protocol.send_hello((address, port), name, self.num_of_proc)
        self.working_thread = threading.Thread(target=self.workloop)
        self.working_thread.start()
        while True:
            if self.disconnect: return
            self.handle_message()

    def workloop(self):
        while True:
            if self.disconnect: return
            if self.stage == self.LOGGING_IN:
                continue
            if self.stage == self.WAITING_TO_ASK:
                self.stage = Client.ASKED
                self.protocol.request_work()
            if self.stage == Client.ASKED:
                continue
            if self.stage == Client.GOT_WORK:
                i = MD5Searcher().find_hash(self.target_hash, self.num_of_proc, self.start, self.end)
                if i != -1: # found
                    self.protocol.send_found(i, self.job_id, md5(str(i).encode("utf-8")).hexdigest())
                    self.stage = self.IDLE
                else:
                    self.stage = Client.WAITING_TO_ASK
                    self.protocol.send_done(self.end, self.job_id)
            if self.stage == Client.REGISTERING_OR_LOGGING_IN:
                while True:
                    registering_or_logging_in = input("Register [1]\nLogging in [2]\n")
                    if registering_or_logging_in == "1":
                        user_name = input("Username: ")
                        password = input("Password: ")
                        self.protocol.send_register(user_name, password)
                        self.stage = Client.IDLE
                        break
                    if registering_or_logging_in == "2":
                        user_name = input("Username: ")
                        password = input("Password: ")
                        self.protocol.send_login(user_name, password)
                        self.stage = Client.IDLE
                        break

    def handle_message(self):
        if self.disconnect: return
        msg = self.protocol.recv_message()
        print(msg)
        if msg["type"] == Protocol.WELCOME:
            self.target_hash = msg["target_hash"]
            self.logged_in = True
            self.stage = Client.REGISTERING_OR_LOGGING_IN

        if msg["type"] == Protocol.WORK:
            self.target_hash = msg["target_hash"]
            self.start = msg["start"]
            self.end = msg["end"]
            self.job_id = msg["job_id"]
            self.stage = Client.GOT_WORK

        if msg["type"] == Protocol.REGISTERED:
            self.stage = Client.REGISTERING_OR_LOGGING_IN

        if msg["type"] == Protocol.LOGIN_OK:
            self.stage = Client.WAITING_TO_ASK

        if msg["type"] == Protocol.STOP:
            self.protocol.close()
            self.disconnect = True
        if msg["type"] == Protocol.ERROR:
            print(f"An error {msg['code']} occurred with message {msg['message']}")



if __name__ == '__main__':
    c = Client("127.0.0.1", 50505, "Roy67")

