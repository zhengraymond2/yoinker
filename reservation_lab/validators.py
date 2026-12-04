"""Read-only readiness checks over registered accounts, safe for model tools."""
from .domain import clean_text, validate_client


REQUIRED_USER_FIELDS = ('name', 'email', 'payment_method')


def validate_user_details(store, user_id, conn=None):
    """Return readiness and missing fields for a persisted account.

    ``user_id`` is the saved account ID, never an email or a model-provided
    profile. Only saved, owned payment records count; synthetic provider payment
    references do not. The result contains no contact or payment credentials.
    Callers exposing this helper must enforce ownership before calling it.
    ``conn`` allows an atomic watch creation or pre-submission check.
    """
    user_id = clean_text(user_id, 'user_id', 512)
    if not user_id or any(ord(c) < 32 or ord(c) == 127 for c in user_id):
        raise ValueError('user_id must be nonempty single-line text')
    with store._using(conn) as connection:
        user = store.get('accounts', user_id, connection)
        present = set()
        if user:
            for field in ('name', 'email'):
                try:
                    value = validate_client({field:user.get(field)})[field]
                except ValueError:
                    continue
                if value:
                    present.add(field)
            if any(method.get('user_id') == user_id and method.get('id')
                   for method in store.list('payment_methods', connection)):
                present.add('payment_method')
        missing = [field for field in REQUIRED_USER_FIELDS if field not in present]
        return {'user_id':user_id, 'valid':not missing,
                'status':'ready' if not missing else 'needs_information' if user else 'failed',
                'reason_code':'user_details_complete' if not missing else 'user_details_missing' if user else 'user_not_found',
                'required_fields':list(REQUIRED_USER_FIELDS), 'missing_fields':missing,
                'profile_path':'/profile'}


def user_details_message(result):
    """Plain reminder suitable for the durable outbox; never request card data."""
    fields = ', '.join(field.replace('_', ' ') for field in result['missing_fields'])
    return ('Please complete your '+fields+' in your profile at /profile before I can reserve an opening. '
            'Add payment methods securely in your profile; do not email card details.')
