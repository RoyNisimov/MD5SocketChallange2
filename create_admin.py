import getpass
import os
import time

from database import Database
import json
if __name__ == '__main__':
    username = input("Username: ")
    passwd = getpass.getpass(prompt="Password: ")
    with open("server_config.json", 'r') as f:
        conf = json.loads(f.read())
    p = conf["db_path"]
    with Database(p) as db:
        salt = os.urandom(16).hex()
        db.execute("INSERT INTO users (username_hash, salt, password_hash, created_at, is_admin) VALUES (?, ?, ?, ?, 1)",
                     (Database.hash_func(username), salt,
                      Database.hash_func(salt + passwd), time.time()))







