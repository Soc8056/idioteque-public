"""Does mail work? Run it, read the last line.

  python3 tools/mail_check.py

Asks for the app password rather than taking it as an argument, so it never
lands in shell history. Tests the three things that can be switched off,
separately, so the answer is which one -- not just "no".
"""

from __future__ import annotations

import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    user = os.environ.get("MAIL_USER") or input("your school email address: ").strip()
    pw = os.environ.get("MAIL_APP_PASSWORD") or getpass.getpass(
        "the 16-character app password (typing is hidden): ")
    pw = pw.replace(" ", "")          # Google shows it in spaced groups of four

    if not user or not pw:
        print("\nneed both an address and an app password. nothing to test.")
        return 1
    if len(pw) != 16:
        print(f"\nthat password is {len(pw)} characters, not 16. an app password is "
              "16 letters. if you pasted your normal Gmail password, that won't work "
              "-- it has to be an app password.")
        return 1

    os.environ["MAIL_USER"] = user
    os.environ["MAIL_APP_PASSWORD"] = pw
    from idioteque import mail
    mail.USER, mail.APP_PASSWORD = user, pw

    print()
    # 1. can we log in at all
    try:
        with mail._connect() as conn:
            print("[ok]   logged in -- IMAP is on and the app password works")

            # 2. can we read the inbox
            typ, _ = conn.select("INBOX", readonly=True)
            if typ != "OK":
                print("[fail] logged in but cannot open the inbox. unusual -- "
                      "send me this output.")
                return 1
            n = len(mail.recent(days=3, limit=5))
            print(f"[ok]   read the inbox -- {n} message(s) in the last 3 days")

            # 3. can we put a draft there
            box = mail._special(conn, r"\Drafts", "")
            if not box:
                print("[warn] reading works, but Gmail is not advertising a Drafts "
                      "folder. drafting may fail. send me this output.")
                return 1
            print(f"[ok]   found the drafts folder -- {box}")
    except Exception as e:
        msg = str(e)
        print("[fail] could not log in.\n")
        if "login refused" in msg or "AUTHENTICATIONFAILED" in msg.upper():
            print("that means one of three things, in order of likelihood:\n"
                  "  1. the app password is wrong or was revoked -- make a fresh one\n"
                  "  2. IMAP is switched off in Gmail settings\n"
                  "  3. your school's admins block this for student accounts\n\n"
                  "if you just created the password, wait a minute and retry -- "
                  "Google is sometimes slow to activate it.")
        else:
            print(f"the error was: {msg}")
        return 1

    print("\n>>> IT WORKS. nothing is blocked. <<<")
    print("\nsave these two lines wherever the other secrets live on the box:")
    print(f"  MAIL_USER={user}")
    print("  MAIL_APP_PASSWORD=<the password you just typed>")
    return 0


if __name__ == "__main__":
    sys.exit(main())
