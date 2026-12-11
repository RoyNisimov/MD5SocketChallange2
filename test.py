import tkinter as tk
from tkinter import messagebox


class AuthApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Login / Register")
        self.root.geometry("340x250")
        self.root.resizable(False, False)

        # Populated on submit
        self.mode_var = tk.StringVar(value="login")
        self.username_var = tk.StringVar()
        self.password_var = tk.StringVar()
        self.username: str = ""
        self.password: str = ""
        self.action: str = ""

        self._build_ui()

    def _build_ui(self) -> None:
        container = tk.Frame(self.root, padx=24, pady=20)
        container.pack(fill="both", expand=True)

        mode_bar = tk.Frame(container)
        mode_bar.pack(fill="x", pady=(0, 14))

        tk.Radiobutton(
            mode_bar,
            text="Login",
            variable=self.mode_var,
            value="login",
            indicatoron=False,
            command=self._sync_button,
        ).pack(side="left", expand=True, fill="x")

        tk.Radiobutton(
            mode_bar,
            text="Register",
            variable=self.mode_var,
            value="register",
            indicatoron=False,
            command=self._sync_button,
        ).pack(side="left", expand=True, fill="x")

        tk.Label(container, text="Username", anchor="w").pack(fill="x")
        username_entry = tk.Entry(container, textvariable=self.username_var)
        username_entry.pack(fill="x", pady=(2, 10))
        username_entry.focus()

        tk.Label(container, text="Password", anchor="w").pack(fill="x")
        password_entry = tk.Entry(
            container, textvariable=self.password_var, show="*"
        )
        password_entry.pack(fill="x", pady=(2, 16))
        password_entry.bind("<Return>", lambda _event: self._submit())

        self.submit_btn = tk.Button(
            container, text="Login", command=self._submit, height=2
        )
        self.submit_btn.pack(fill="x")

    def _sync_button(self) -> None:
        label = "Login" if self.mode_var.get() == "login" else "Register"
        self.submit_btn.config(text=label)

    def _submit(self) -> None:
        username = self.username_var.get().strip()
        password = self.password_var.get()

        if not username or not password:
            messagebox.showwarning("Missing Input", "Enter both a username and password.")
            return

        self.action = self.mode_var.get()
        self.username = username
        self.password = password

        # Use self.action, self.username, and self.password here
        print(f"[{self.action}] username={self.username!r}, password={self.password!r}")
        messagebox.showinfo("Submitted", f"{self.action.capitalize()} captured for '{self.username}'.")


if __name__ == "__main__":
    root = tk.Tk()
    app = AuthApp(root)
    root.mainloop()