import tkinter as tk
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

                r = self.open_tk_window()
                # 0 = Sign in
                # 1 = Register
                if r[2] == 1:
                    self.protocol.send_register(r[0], r[1])
                    self.stage = Client.IDLE
                elif r[2] == 0:
                    self.protocol.send_login(r[0], r[1])
                    self.stage = Client.IDLE


    def open_tk_window(self) -> tuple[str, str, int] | None:
        root = tk.Tk()
        root.title("Submission form")
        root.geometry("400x250")  # width x height in pixels

        mode = tk.StringVar(value="signin")
        result: tuple[str, str, int] | None = None

        def close_with(value: tuple[str, str, int] | None) -> None:
            nonlocal result
            result = value
            root.destroy()
            root.quit()

        def update_mode(*_args: object) -> None:
            is_register = mode.get() == "register"
            root.title("Register" if is_register else "Sign In")
            submit_btn.config(text="Register" if is_register else "Sign In")
            signin_btn.config(relief="raised" if is_register else "sunken")
            register_btn.config(relief="sunken" if is_register else "raised")
            error_label.config(text="")

        def on_submit(_event: tk.Event | None = None) -> None:
            username = username_entry.get().strip()
            password = password_entry.get()
            if not username or not password:
                error_label.config(text="Username and password are required.")
                return
            mode_code = 1 if mode.get() == "register" else 0
            close_with((username, password, mode_code))

        root.protocol("WM_DELETE_WINDOW", lambda: close_with(None))
        mode.trace_add("write", update_mode)

        toggle_frame = tk.Frame(root, pady=10, padx=24)
        toggle_frame.pack(fill="x")
        signin_btn = tk.Button(toggle_frame, text="Sign In", command=lambda: mode.set("signin"))
        register_btn = tk.Button(toggle_frame, text="Register", command=lambda: mode.set("register"))
        signin_btn.pack(side="left", expand=True, fill="x", padx=(0, 5))
        register_btn.pack(side="right", expand=True, fill="x", padx=(5, 0))

        form_frame = tk.Frame(root, padx=24)
        form_frame.pack(fill="both", expand=True)

        tk.Label(form_frame, text="Username", anchor="w").pack(fill="x")
        username_entry = tk.Entry(form_frame)
        username_entry.pack(fill="x", pady=(2, 8))

        tk.Label(form_frame, text="Password", anchor="w").pack(fill="x")
        password_entry = tk.Entry(form_frame, show="*")
        password_entry.pack(fill="x", pady=(2, 12))

        submit_btn = tk.Button(form_frame, text="Sign In", command=on_submit)
        submit_btn.pack(fill="x")

        error_label = tk.Label(form_frame, text="", fg="red")
        error_label.pack(pady=(4, 0))

        root.bind("<Return>", on_submit)
        update_mode()
        username_entry.focus_set()

        root.mainloop()
        return result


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

