"""Closure values are visible only to their author and administrators."""
def can_view_closure(user, author):
    return bool(user and (user.get('role') == 'admin' or (
        user.get('username') and author and user['username'] == author)))
