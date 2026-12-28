# scripts/

This file lists the **access-control (RBAC) scripts**, `verify/verify_events.py` and the checks for OCS VR's missions and classes: what each one is, why it exists, and
when to run it. The older `verify_*.py` and `db_*.py` scripts are not listed here yet; each has its purpose in the docstring
at the top of the file.

None of these scripts is part of the running app, and nothing in the app imports them. Run each from the repo root.

- The scripts that call routes (`rbac_prober.py`, and anything that runs it) do it on a throwaway copy of the app: a copy of
  the tracked files, a clean environment with no provider keys, no network, and fresh throwaway data for every call. They
  cannot change your database or your files, and they cannot spend a provider's credit.
- `rbac_inventory.py` calls no route. It loads the app the way starting it does, which can create the app's usual empty
  `instance/` files if they are missing.
- The `verify_*.py` scripts that need accounts use a throwaway SQLite database and leave yours alone.

## Where things are

| Folder | What is in it |
|---|---|
| `verify/` | The checks: each `verify_*.py` proves one thing about the app and exits 0 when it holds. `run_all.py` runs them all. |
| `rbac/` | The access-control tools (inventory, prober, reconcile) and the small apps and the labelled list the checks use. |
| `scripts/` (here) | Tools for running the app and its data: `db_*.py`, `init_posts.py`, `remove_user.py`, `copy_spring_preferences.py`, `make_vr_missions.py`, `venv.sh`, and `old/`. |

To run every check: `python scripts/verify/run_all.py` (eight to ten minutes; it names each check as it goes, and shows the end
of the output of any that fails). `python scripts/verify/run_all.py permissions cors` runs only the checks with those words
in their name, and `--list` prints the names.

## How they fit together

```
rbac/rbac_inventory.py   what the code says guards each route ----+
                                                             +--> rbac/rbac_reconcile.py --> where they differ
rbac/rbac_prober.py      what each route really answers ----------+                |
                                                                              v
model/dataconfigs/permissions.json   who may make each request (data)
      |
      +--> verify/verify_permissions.py   fails when the file and the routes disagree
      |
      +--> api/access.py   checks every request against it (shadow mode until `enforce` names callers)
                 |
                 +--> verify/verify_access.py   proves enforcing it changes no answer
```

Reports from `rbac_inventory.py`, `rbac_prober.py` and `rbac_reconcile.py` show which routes are open, so write them
outside the repo with `--out` and do not commit or post them. With no `--out` they print counts only.

## The scripts

| Script | What it does | Why it exists | When to run | Takes |
|---|---|---|---|---|
| `verify/verify_vr_missions.py` | Checks the list of the VR game's missions, who may read it, and that a damaged list stops the app at startup. Runs on a throwaway database. | Teachers assign from this list, and a wrong ID would never be finished. | After running `make_vr_missions.py`, or changing `model/vr_missions.py`. | 5 s |
| `verify/verify_vr_assignments.py` | Checks OCS VR classes and assignments: who may use each route, how a result is worked out, backup and restore, and deleted accounts. Runs on a throwaway database. | Teachers grade from these results, and students must never see each other's. | After changing `api/vr_class_api.py`, `model/vr_assignment.py` or `model/training.py`. | 30 s |
| `verify/verify_vr_class_sharing.py` | Checks classes with several teachers, OCS groups, places kept for people who haven't been here, and that a teacher reads the progress of their own learners only. Runs on a throwaway database. | A teacher must never see another teacher's students. | After changing `api/vr_class_api.py`, `model/vr_class_people.py` or `api/training_api.py`. | 30 s |
| `ocs_stand_in.py` | Plays the OCS server's sign-in on your computer, with made up people, and can start this backend next to it. Its docstring has every option. | So the OCS sign-in can be tried without the real server. | While working on the hub, the game or the sign-in. Never on a server. | n/a |
| `ocs_accounts.py` | Lists which account belongs to which OCS person, and joins old accounts to theirs from a list. A dry run unless you add `--apply`. | People had an account here before they could use their OCS one. | On the server, with a list an Admin has checked. | n/a |
| `verify/verify_ocs_sign_in.py` | Tries every way around the OCS sign-in: somebody else's user ID, an old login on a shared computer, bad tokens, changes from other websites, and an OCS server that is slow, gone or strange. | It decides who somebody is. | After changing `api/ocs_identity.py`, `api/authorize.py`, `api/access.py` or `not_with_ocs` in `permissions.json`. | 30 s |
| `verify/verify_ocs_accounts.py`, `verify/verify_ocs_join.py`, `verify/verify_vr_profile_merge.py` | Check which account somebody gets, what joining an old one does, and that merging two saves loses no result. | Nobody may get another person's account, and nobody may lose their scores. | After changing `model/ocs_link.py`, `ocs_accounts.py` or `model/vr_profile_merge.py`. | 60 s |
| `verify/verify_lesson_result.py` | Checks every answer a lesson page on the OCS website gets when it asks whether somebody finished a lesson in the game, and that a student has no way to another student's result. Runs on a throwaway database, with the stand-in as OCS. | The page gives credit for finishing. | After changing `api/personal_best_api.py`, `model/personal_best.py` or `api/ocs_identity.py`. | 10 s |
| `verify/verify_sign_up_setting.py`, `verify/verify_ocs_stand_in.py` | Check that `VR_SIGN_UP=closed` closes every public way to make an account, and that the stand-in answers like OCS. | The first is switched on last, on the real server. | After changing `api/sign_up_setting.py` or `ocs_stand_in.py`. | 30 s |
| `verify/verify_account_privacy.py` | Checks that the list of accounts is for Teachers and Admins only and that signing up with a taken user ID shows nothing about its account, and asks every other route a student, mentor, guest or visitor can read, looking for someone else's email, student ID, grades, section or password. Runs on a throwaway database with the network off. | One route that returns whole accounts shows everybody's details. | After adding a route that answers with accounts, or changing `permissions.json`. | 30 s |
| `verify/verify_classroom_access.py` | Checks that only Teachers and Admins can use the class routes, and that students, mentors, guests and signed-out visitors are refused. Runs on a throwaway database. | The class routes answer with students' names. | After changing `api/classroom_api.py` or its entries in `permissions.json`. | 4 s |
| `verify/verify_cookie_names.py` | Checks that the login cookie names come from `.env`, that signing in sets and signing out clears that name, that a login under the shared OCS name is ignored, that the game's Bearer header works, and that `nginx_vr_backend.conf` keeps the cookie on our own server. Runs on a throwaway database with the network off. | With the shared name, signing in to OCS signs you out of OCS VR. | After changing how sign-in works, the two names, or `nginx_vr_backend.conf`, and after taking a new `api/user.py` from upstream. | 4 s |
| `verify/verify_docker_ignore.py` | Checks that `.dockerignore` keeps `.env`, databases, backups and local files out of the Docker image, that every file in the repo still goes in, and that `docker-compose.yml` gives the container its settings and `instance/` another way. Needs no Docker. | The Dockerfile copies the whole folder, and the image needs none of those. | After changing `.dockerignore`, the Dockerfile or `docker-compose.yml`, or adding a file with secrets or people's data. | 1 s |
| `verify/verify_events.py` | Checks the Event Service (`/api/event`) end to end on a throwaway database with the network off: the `event_rules.json` loader, drafts staying private, RSVPs with capacity and a waitlist, QR check-in, files and video links (S3 with a fake client), the backup bundle, the `permissions.json` entries and the error codes, plus an archived event staying read only, two requests for one person at once, the day the clocks change, numbers too big for the database, and links a browser would read differently. 65 numbered checks. | An event's rules only show in a sequence (publish, open registration, fill it, check in), and every refusal must carry the code a page words it by. | After changing `api/event.py`, a `model/event*.py` file or `event_rules.json`, and before merging. | 5 s |
| `rbac/rbac_inventory.py` | Lists every route and what the code says guards it: the decorators, the role list the running app holds, what the function itself checks about the caller. Reads only; never calls a route. | Nobody can see the guards of all 250 method-and-route pairs at once. This is the written side of the evidence. | To see how every route is guarded, after adding or changing routes, and as input to `rbac_reconcile.py`. | 3 s |
| `rbac/rbac_fixture_app.py` | A tiny app with one route for each way this project guards (or fails to guard) a route. | Gives `verify_rbac_inventory.py` known answers to check the inventory against. | Never on its own. | n/a |
| `verify/run_all.py` | Runs every `verify_*.py` one after the other, each in its own process, and prints pass or FAIL with the seconds for each. | So there is one command that says whether anything is broken, instead of knowing the names of the scripts. | Before opening a pull request, and after changing a route, a guard or a data file. | 5 to 6 min |
| `verify/verify_rbac_inventory.py` | Checks that the inventory reads every fixture route correctly, gives the same answer twice, and can inventory this project. | So the inventory can be trusted. | After changing `rbac_inventory.py`, or the shape of `auth_required` / `token_required`. | 2 s |
| `rbac/rbac_prober.py` | Calls every route as nine kinds of caller (anonymous, invalid token, guest, user, mentor, teacher, admin, inactive mentor, expired guest) and records the status, any redirect, whether canary data came back, and whether the call wrote. | The code can only suggest who gets in: a check inside a function, a hook or an error can make the answer differ. This is what the app really does. | Before changing who may do what, and as input to `rbac_reconcile.py`. `--only TEXT` limits it to some routes and `--callers a,b` to some callers. | 55 s for both modes |
| `rbac/rbac_probe_fixture.py` | A tiny app with one route for each case the prober must get right: open, refused, leaking, writing, crashing, trying the network, hanging. | Gives `verify_rbac_prober.py` known answers. | Never on its own. | n/a |
| `verify/verify_rbac_prober.py` | Checks every prober record against what the fixture route does, and each safety rule: clean environment, network off, fresh data, inert code payload, nothing written to the repo. | So the prober can be trusted, and so running it is known to be safe. | After changing `rbac_prober.py`. | 24 s |
| `rbac/rbac_reconcile.py` | Joins the inventory and the prober results and names each way the answers differ from the guard: a caller the guard should refuse who got in, a check inside the code, a route that fails only for anonymous callers, and so on. `--sample` also checks the reading against 40 hand-labelled routes. | One kind of evidence can be wrong; the two together show which routes need a person to look. | When you want that comparison, for example before changing a route's guard. It runs both tools itself unless given saved reports with `--inventory` and `--probe`. | 1 min (0 s from saved reports) |
| `rbac/rbac_sample_labels.py` | 40 routes labelled by a person reading each handler, drawn from every kind of guard. Data, not a program. | A tool checked only against itself proves nothing; this is the person's answer. | Never on its own. Edit it only when a labelled route's guard really changes. | n/a |
| `verify/verify_rbac_reconcile.py` | Checks each comparison rule on small records written for it, then runs the tools on this project against the 40 labelled routes. | So the comparison can be trusted. | After changing `rbac_reconcile.py` or `rbac_inventory.py`. | 65 s |
| `verify/verify_permissions.py` | Checks `model/dataconfigs/permissions.json` against the app: every route has an entry and every entry has a route, the file says what the guards say, no request not listed as open answers a caller with no account (it really calls them). | So the file can never drift from the code, and a new route cannot be added without deciding who may call it. | **Whenever a route is added or changed, and before merging.** Not run by CI yet. | 23 s |
| `verify/verify_access.py` | Checks the request check in `api/access.py` on a small app, then calls every route as every kind of caller in both modes, once in shadow mode and once enforced for everyone, and fails if any answer differs, except the requests the file holds tighter than their guard on purpose, which may change only to a 401 or 403. | This is the gate for turning enforcement on: it shows that enforcing the file changes no answer except the ones the file was written to change. | Before adding a caller to `enforce` in `permissions.json`, and after changing `api/access.py` or `api/authorize.py`. | 2.5 min |
| `verify/verify_admin_panel.py` | Checks that the website's admin panel gets the same accounts and actions Flask's User Management page shows, who may reset a password, and who may edit a section. Runs on a throwaway database. | The panel and the page are two views of the same rules; this keeps them the same. | After changing `api/admin_panel_api.py`, `api/section.py` or `templates/u2table.html`. | 10 s |
| `verify/verify_feedback_access.py` | Checks who may read feedback: all of it only for an Admin, one account's for that account or an Admin, and that sending feedback still works with no account. Runs on a throwaway database with the GitHub call replaced. | `permissions.json` lets any signed-in account reach `GET /api/feedback/user/<uid>`; the route itself must refuse another account's uid, and this is what proves it does. | After changing `api/feedback_api.py` or the feedback entries in `permissions.json`. | 30 s |
