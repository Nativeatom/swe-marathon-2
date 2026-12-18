# Local UI test accounts

`test_accounts.json` contains all five synthetic test identities and their login passwords. They may be used with the local development UI only. Usernames are case-sensitive; the existing Bob account uses `bob`.

From the task directory, initialize or verify the accounts:

```sh
python3 tests/setup_test_accounts.py
```

The command creates or verifies the accounts using HTTP registration and login against `experiment/local-ui.sqlite3`. It verifies the current-user identity and logs out each test session. It can be rerun without creating duplicates. An existing account with a conflicting password causes an error instead of changing the password.

To use the accounts in the UI:

```sh
bash solution/solve.sh --port 8080 --db "$(pwd)/experiment/local-ui.sqlite3"
```

Open `/app` on the local service. The scenario descriptions identify intended testing roles; every account has the same application privileges and resource permissions are determined by ownership. Account initialization does not upload videos or establish channel subscriptions.
