#!/usr/bin/env python3
"""ocs_accounts.py
See which OCS VR account belongs to which OCS person, and join accounts that were here before OCS sign-in to the
people they belong to. For an Admin on the server.

  python scripts/ocs_accounts.py list                      # every account, and the OCS person it belongs to
  python scripts/ocs_accounts.py list --names              # with their names
  python scripts/ocs_accounts.py join people.csv           # dry run: shows what each row would do, changes nothing
  python scripts/ocs_accounts.py join people.csv --apply   # really do it
  python scripts/ocs_accounts.py join people.csv --relink  # also move people and accounts that are linked already

On the server, from the Flask folder:
  docker compose exec web python scripts/ocs_accounts.py list

The file is a CSV with the header ocs_id,ocs_uid,vr_uid. Each row says: this person on OCS (their id and their user ID
there) owns this account here. Nothing can check that for you, so only list people you are sure about.

What a row does:
  - The account belongs to that person from then on. A student's gets a new random password that nobody knows, and
    everybody who is signed in with the old one is signed out. A staff account keeps its password.
  - If the person has been here already, an account was made for them (such as ana-ocs). Its training sessions, class
    and assignment places and classes move to the old account. Two saved games become one that has every result of
    both (model/vr_profile_merge.py), and a copy of each as it was goes into instance/backups/. Then the emptied
    account is switched off, and its user ID stays kept for this person.

It refuses a row, and changes nothing for it, when:
  - no account has that vr_uid (capitals count), or it was joined into another account,
  - the account is switched off: the person would be locked out. Such rows are marked, and named together at the end, so
    that staff can decide about each,
  - it is the last active Admin's account,
  - the account belongs to somebody else already, or the person to an account that wasn't made for them. --relink moves
    them, for somebody whose id or user ID on OCS has changed,
  - another row has the same person or the same account.
A file it can't read is refused as a whole.

Each row is one transaction: all of it happens, or none of it does. No password or email is ever shown.

Exit: 0 every row is fine (done, or already so), 1 any row refused or failed, or a file that can't be used.
"""
import argparse
import csv
import json
import logging
import os
import re
import sys
from collections import Counter
from datetime import timedelta

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
sys.path.append(os.path.abspath(os.path.dirname(__file__)))
from sqlalchemy import inspect, text
from main import app, db  # registers every model
from model import account_types, training, vr_profile_merge
from model.ocs_link import OCS_ID_MAX, TEXT_MAX, OcsJoinedUid, OcsLink, OcsPerson, account, is_kept, random_password, uid_key
from model.user import User
from model.vr_profile import DATA_MAX_BYTES, VRProfile
from remove_user import _references

HEADER = ['ocs_id', 'ocs_uid', 'vr_uid']
BACKUP_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'instance', 'backups'))


class Refused(Exception):
    """Why a row can't be done. Raised before anything of it is written."""


def shown(value):
    """Text for the terminal: somebody chose it, so nothing in it may do more than show."""
    return ''.join(letter if letter.isprintable() else '?' for letter in str(value))


# ── list ──────────────────────────────────────────────────────────────────────────────────────

def list_accounts(names=False, out=print):
    with app.app_context():
        sessions = dict(db.session.execute(text('SELECT user_id, COUNT(*) FROM training_sessions GROUP BY user_id')).all())
        links = {link.user_id: link for link in OcsLink.query}
        rows = [('uid', 'role', 'active', 'sessions', 'ocs_uid', 'ocs_id') + (('name',) if names else ())]
        for user_id, uid, role, active, name in db.session.query(User.id, User._uid, User._role, User.active, User._name).order_by(User._uid):
            link = links.get(user_id)
            rows.append((uid, role, 'yes' if active else 'no', sessions.get(user_id, 0), link.ocs_uid if link else '-', link.ocs_id if link else '-')
                        + ((name,) if names else ()))
        rows = [[shown(cell) for cell in row] for row in rows]
        widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
        for row in rows:
            out('  '.join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
        out(f'\n{len(rows) - 1} accounts, {len(links)} linked to somebody on OCS')
    return 0


# ── The file ──────────────────────────────────────────────────────────────────────────────────

def read_file(path):
    """[(line, ocs id, OCS user ID, user ID here)], or a ValueError when the file can't be used."""
    try:
        with open(path, encoding='utf-8-sig', newline='') as fh:
            reader = csv.reader(fh, strict=True)
            lines = [(reader.line_num, cells) for cells in reader if cells]
    except (OSError, UnicodeDecodeError, csv.Error) as error:
        raise ValueError(f"can't read the file: {error}")
    if not lines or [cell.strip() for cell in lines[0][1]] != HEADER:
        raise ValueError(f"the first line must be {','.join(HEADER)}")
    if len(lines) == 1:
        raise ValueError('there are no rows in it')
    rows = []
    for line, cells in lines[1:]:
        if len(cells) != len(HEADER):
            raise ValueError(f'line {line} has {len(cells)} values, not {len(HEADER)}')
        number, ocs_uid, vr_uid = cells[0].strip(), cells[1].strip(), cells[2]
        if not re.fullmatch('[0-9]{1,10}', number) or not 0 < int(number) <= OCS_ID_MAX:
            raise ValueError(f'line {line}: ocs_id must be a whole number from 1')
        if not ocs_uid or len(ocs_uid) > TEXT_MAX or not vr_uid.strip():
            raise ValueError(f'line {line}: a user ID is missing or too long')
        rows.append((line, int(number), ocs_uid, vr_uid))
    return rows


def said_twice(rows):
    """{line: why} for the rows that name the same person or the same account as another row. Which one is right is
    for whoever wrote the list to say, so none of them is done."""
    twice = {}
    for what, key in (('OCS id', lambda row: row[1]), ('OCS user ID', lambda row: uid_key(row[2])), ('account here', lambda row: row[3])):
        count = Counter(key(row) for row in rows)
        for row in rows:
            if count[key(row)] > 1:
                twice.setdefault(row[0], f'another row has the same {what}')
    return twice


# ── join ──────────────────────────────────────────────────────────────────────────────────────

def _is_last_admin(user):
    admin = account_types.admin_role()
    return user._role == admin and user.active and User.query.filter_by(_role=admin, active=True).count() == 1


def _count(sql, **values):
    return db.session.execute(text(sql), values).scalar()


def _move_places(table, group, old, new):
    """Move the rows of one person to another account. In a group (a class, an assignment) that has both, the row that
    is there stays and the other goes. (moved, already there)"""
    both = [row[0] for row in db.session.execute(text(f'SELECT {group} FROM {table} WHERE user_id = :new'), {'new': new})]
    mine = [row[0] for row in db.session.execute(text(f'SELECT {group} FROM {table} WHERE user_id = :old'), {'old': old})]
    for shared in set(both) & set(mine):
        db.session.execute(text(f'DELETE FROM {table} WHERE user_id = :old AND {group} = :id'), {'old': old, 'id': shared})
    db.session.execute(text(f'UPDATE {table} SET user_id = :new WHERE user_id = :old'), {'new': new, 'old': old})
    return len(set(mine) - set(both)), len(set(both) & set(mine))


def _move_teacher_places(old, new):
    """Co-teacher places (vr_class_teachers). Whoever owns a class isn't its co-teacher too."""
    db.session.execute(text('DELETE FROM vr_class_teachers WHERE user_id IN (:old, :new)'
                            ' AND class_id IN (SELECT id FROM vr_classes WHERE owner_id = :new)'), {'old': old, 'new': new})
    return _move_places('vr_class_teachers', 'class_id', old, new)[0]


def _save_of(profile):
    """The game's save in a profile, or {} for one that can't be read."""
    try:
        data = json.loads(profile.data)
    except (ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _keep_copy(profile, copies):
    """The profile as it is, in a file only this user of the server can read."""
    os.makedirs(BACKUP_DIR, exist_ok=True)
    path = os.path.join(BACKUP_DIR, f"vr_profile_{training.utcnow():%Y%m%d_%H%M%S_%f}_{profile.user_id}.json")
    copy = {'learner_id': profile.user.uid, 'schema_version': profile.schema_version, 'data': _save_of(profile) or profile.data,
            'updated_at': training.iso(profile.updated_at)}
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='utf-8') as fh:
        copies.append(path)
        json.dump(copy, fh)


def _join_saves(old, new, apply, say, copies):
    """The saved game of the emptied account (old) goes into the one that stays (new)."""
    other, kept = VRProfile.of(old.id), VRProfile.of(new.id)
    if other is None:
        return
    if kept is None:
        other.user_id = new.id
        say('its saved game moves over')
        return
    if apply:
        for profile in (kept, other):
            _keep_copy(profile, copies)
    kept_save, other_save = _save_of(kept), _save_of(other)
    if kept_save and other_save:
        # The merge takes a reset for one that the other save hasn't heard of yet. These were two accounts, where a reset on
        # one says nothing about the other. With the same resets in both, nothing is taken away.
        other_save = {**other_save, 'reset_at': kept_save.get('reset_at')}
    now = training.utcnow()
    try:
        merged = vr_profile_merge.merge(kept_save, other_save, now)
        merged['learner_uid'] = new.uid
        merged = json.dumps(merged, separators=(',', ':'))
        why = None if len(merged.encode('utf-8')) <= DATA_MAX_BYTES else 'together they are too big'
    except Exception as error:  # a save nobody thought of must not keep somebody from their account
        why = f"they can't be read together ({type(error).__name__})"
    if why is None:
        say('its saved game is merged with the one here')
        if not kept_save or not other_save:
            say(f"NOTE: {'the one here' if not kept_save else 'its own'} is empty or can't be read, so nothing came from it")
        kept.data = merged
    else:
        newer_is_other = vr_profile_merge.other_is_newer(kept_save, other_save)
        say(f"its saved game is NOT merged: {why}. The newer one stays as it is, which is {'the other one' if newer_is_other else 'the one here'}")
        if newer_is_other:
            kept.data = other.data
    kept.schema_version = max(kept.schema_version, other.schema_version)
    # Whole seconds, and later than both: every device that looks sees that the save has changed.
    kept.updated_at = max(now, kept.updated_at + timedelta(seconds=1), other.updated_at + timedelta(seconds=1)).replace(microsecond=0)
    db.session.delete(other)
    if apply:
        for path in copies:
            say(f'a copy as it was: {path}')
    else:
        say('a copy of both as they were goes into instance/backups/')


def _empty_into(old, new, apply, say, copies):
    """Everything the account made for somebody (old) has here goes to their account from before (new)."""
    ids = {'old': old.id, 'new': new.id}
    say(f'{old.uid!r} was made for them, and goes into {new.uid!r}:')
    if not old.active:
        say(f'  NOTE: {old.uid!r} was switched off by staff. With {new.uid!r} they can get in again')
    sessions = db.session.execute(text('UPDATE training_sessions SET user_id = :new WHERE user_id = :old'), ids).rowcount
    say(f'  {sessions} training session(s) move')
    owned = db.session.execute(text('UPDATE vr_classes SET owner_id = :new WHERE owner_id = :old'), ids).rowcount
    if owned:
        say(f'  {owned} class(es) of theirs move')
    if inspect(db.session.connection()).has_table('vr_class_teachers'):
        say(f'  {_move_teacher_places(old.id, new.id)} co-teacher place(s) move')
    for table, group, what in (('vr_class_learners', 'class_id', 'class'), ('vr_assignment_learners', 'assignment_id', 'assignment')):
        moved, there = _move_places(table, group, old.id, new.id)
        say(f"  {moved} {what} place(s) move{f', {there} it has already' if there else ''}")
    _join_saves(old, new, apply, lambda line: say('  ' + line), copies)

    # The user IDs that went into the emptied account earlier, and its own
    OcsJoinedUid.query.filter_by(user_id=old.id).update({'user_id': new.id})
    kept = OcsJoinedUid.query.filter_by(key_hash=OcsJoinedUid.hash_of(old.uid)).first()
    if kept is None:
        db.session.add(OcsJoinedUid(old.uid, new))
    else:
        kept.user_id = new.id
    old.active = False
    say(f'  {old.uid!r} is switched off, and nobody else ever gets that user ID')


def _join(ocs_id, ocs_uid, vr_uid, references, relink, apply, say, copies):
    """Do one row in the open transaction. Returns what to add to the log line, or None when it was so already."""
    user = account(vr_uid)
    if user is None:
        raise Refused('no account here has this user ID (capitals count)')
    if is_kept(user.uid):
        raise Refused('this account was joined into another one')
    person = OcsPerson(ocs_id, ocs_uid, ocs_uid, 'User')  # name and role until their next visit, when OCS says them
    link, held = OcsLink.of(person), OcsLink.query.filter_by(user_id=user.id).first()
    if link is not None and link.user_id == user.id:
        say('already theirs, nothing to do')
        return None
    before = link.user if link is not None else None
    if _is_last_admin(user) or (before is not None and link.made and _is_last_admin(before)):
        raise Refused("this is the last active Admin's account")
    if not user.active:
        raise Refused("this account is switched off, so this person couldn't get in with it. Turn it on first")
    if held is not None and not relink:
        raise Refused(f'it belongs to ocs_uid {held.ocs_uid!r} (id {held.ocs_id}) already. --relink if that is the same person')
    if link is not None and not link.made and not relink:
        raise Refused(f"this person has the account {before.uid!r}, which wasn't made for them. --relink to move them")

    say(f'account {user.uid!r} (role {user._role}) belongs to ocs_uid {ocs_uid!r} (id {ocs_id})')
    for other in OcsLink.query.filter_by(uid_key=uid_key(ocs_uid)).order_by(OcsLink.id):
        if other is not held and other.uid_key == uid_key(ocs_uid) and other.ocs_id != ocs_id:
            say(f'NOTE: this OCS user ID was here with id {other.ocs_id} too (account {other.user.uid!r}). Make sure id {ocs_id} is right')
    emptied, held_uid = None, held.ocs_uid if held is not None else None
    if held is not None:
        say(f'RELINK: it is taken from ocs_uid {held.ocs_uid!r} (id {held.ocs_id}), who counts as somebody new from then on')
        if held.ocs_id != ocs_id and held.uid_key != uid_key(ocs_uid):
            say('NOTE: neither the id nor the user ID is the same. Make sure it is the same person')
            # Those belong to whoever had the account until now, and the game would move their waiting scores to this person.
            for kept in OcsJoinedUid.query.filter_by(user_id=user.id):
                say(f'{kept.uid!r} went into it for the person before, and is no longer shown to this one')
                kept.user_id = None
        db.session.delete(held)
        db.session.flush()
    if before is not None and link.made:
        emptied = before
        _empty_into(before, user, apply, say, copies)
    elif before is not None:
        say(f'RELINK: {before.uid!r} was theirs until now. It keeps everything it has, and belongs to nobody on OCS')
        for kept in OcsJoinedUid.query.filter_by(user_id=before.id):
            kept.user_id = user.id  # it was this person's, so it goes where they go

    db.session.expire(user, ['ocs_link'])
    # Before it is linked: from then on a student's account gets no password any more.
    if user._role in account_types.guest_roles():
        say('it was a guest account, and becomes an ordinary one: guest accounts are switched off after a few hours')
        user._role = account_types.ocs_role('other')
    if user._role in account_types.staff_roles():
        say('it is a staff account, so it keeps its password')
    else:
        if apply:
            user.set_password(random_password())
        say('it gets a new random password, and everybody who is signed in with the old one is signed out')
    if link is None:
        db.session.add(OcsLink(person, user, made=False))
    else:
        link.user_id, link.made, link.uid_taken, link.linked_at = user.id, False, False, training.utcnow()
    db.session.flush()
    db.session.expire_all()
    if emptied is None:
        return f', taken from ocs_uid={held_uid!r}' if held_uid else ''
    left = {f'{table}.{column}': found for table, columns in sorted(references.items()) for column in columns
            if (found := _count(f'SELECT COUNT(*) FROM {_quote(table)} WHERE {_quote(column)} = :id', id=emptied.id))}
    if left:
        say(f"NOTE: {emptied.uid!r} still has rows that stay with it: {', '.join(f'{where} {found}' for where, found in left.items())}")
    return f', uid={emptied.uid!r} went into it' + (f', taken from ocs_uid={held_uid!r}' if held_uid else '')


def _quote(name):
    return db.engine.dialect.identifier_preparer.quote(name)


def join_accounts(path, apply=False, relink=False, out=print):
    """Returns the exit code. A dry run does the same work in one transaction and takes all of it back."""
    try:
        rows = read_file(path)
    except ValueError as error:
        out(f'STOP: {error}. Nothing changed.')
        return 1
    with app.app_context():
        db.session.rollback()
        references = _references(inspect(db.engine))
        twice = said_twice(rows)
        done = already = failed = 0
        off = {}  # the accounts in the list that are switched off, with how many training sessions they have
        for line, ocs_id, ocs_uid, vr_uid in rows:
            user = account(vr_uid)
            is_off = user is not None and not user.active and not is_kept(vr_uid)  # one that was emptied stays off
            if is_off:
                off[vr_uid] = _count('SELECT COUNT(*) FROM training_sessions WHERE user_id = :id', id=user.id)
            out(f"line {line}: ocs_uid {ocs_uid!r} (id {ocs_id}) -> {vr_uid!r}{'  [SWITCHED OFF]' if is_off else ''}")
            copies = []
            if apply:
                db.session.rollback()  # see the database as it is now, whatever the row before did
            try:
                if line in twice:
                    raise Refused(twice[line])
                changed = _join(ocs_id, ocs_uid, vr_uid, references, relink, apply, lambda text_line: out(f'  {text_line}'), copies)
                if changed is None:
                    already += 1
                    continue
                if apply:
                    db.session.commit()
                    app.logger.info('AUDIT account uid=%r joined to ocs_uid=%r (ocs id %d)%s, by scripts/ocs_accounts.py', vr_uid, ocs_uid, ocs_id, changed)
                done += 1
            except Refused as reason:
                failed += 1
                out(f'  REFUSED: {reason}')
            except Exception as error:
                db.session.rollback()
                for copy in copies:
                    os.remove(copy)  # nothing changed, so there is nothing to keep a copy of
                out(f'  FAILED, and nothing changed for this row: {type(error).__name__}')
                failed += 1
                if not apply:
                    out('STOP: the rows after this one were not looked at.')
                    break
        db.session.rollback()
        out(f"\n{len(rows)} row(s): {done} {'joined' if apply else 'would be joined'}, {already} so already, {failed} refused or failed")
        if off:
            out('Switched off here, so they are not joined: ' + ', '.join(f'{uid!r} ({sessions} session(s))' for uid, sessions in off.items()))
            out('Decide for each whether staff should switch it on, and then run this again.')
        if not apply:
            out('DRY RUN: nothing changed. Add --apply to do it for real.')
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description='Which OCS VR account belongs to which OCS person.')
    commands = parser.add_subparsers(dest='command', required=True)
    listing = commands.add_parser('list', help='every account, and the OCS person it belongs to')
    listing.add_argument('--names', action='store_true', help="show people's names too")
    joining = commands.add_parser('join', help='join accounts to the OCS people in a CSV (ocs_id,ocs_uid,vr_uid)')
    joining.add_argument('file')
    joining.add_argument('--apply', action='store_true', help='really do it (without it, a dry run)')
    joining.add_argument('--relink', action='store_true', help='also move people and accounts that are linked already')
    args = parser.parse_args()
    if args.command == 'list':
        sys.exit(list_accounts(names=args.names))
    app.logger.setLevel(logging.INFO)  # so the AUDIT lines are written
    sys.exit(join_accounts(args.file, apply=args.apply, relink=args.relink))


if __name__ == '__main__':
    main()
