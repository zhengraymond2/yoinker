"""Validation shared by forms, model tools and the simulated provider.

Validators return fresh JSON-compatible dictionaries and reject unknown keys.
They never accept payment card data: payment references must be synthetic.
"""
from datetime import date
import math
import re

CLIENT_FIELDS = frozenset({'name', 'email', 'phone', 'address', 'group_size', 'vehicle_type', 'vehicle_length', 'payment_reference', 'arrival_time'})
SCENARIOS = frozenset({'success', 'unavailable', 'incompatible', 'missing_information', 'payment_failed', 'disappears', 'technical_error', 'response_lost'})
VEHICLE_TYPES = ('tent', 'car', 'rv')


def clean_text(value, field, maximum):
    """Return stripped text; reject invalid Unicode, controls and oversize input.

    ``value`` must be a string; ``field`` names it in validation errors;
    ``maximum`` limits its length after whitespace trimming. Empty text is
    allowed here; required-field validators impose nonempty constraints. Text
    must contain Unicode scalar values: isolated surrogate code points raise
    ValueError, while valid accented letters and emoji are preserved.
    """
    if not isinstance(value, str):
        raise ValueError(f'{field} must be text')
    if any(0xD800 <= ord(character) <= 0xDFFF for character in value):
        raise ValueError(f'{field} must contain valid Unicode scalar values')
    if any(ord(character) < 32 and character not in '\n\r\t' for character in value):
        raise ValueError(f'{field} contains control characters')
    value = value.strip()
    if len(value) > maximum:
        raise ValueError(f'{field} must contain at most {maximum} characters')
    return value


def _mapping(data, allowed):
    if not isinstance(data, dict):
        raise ValueError('input must be an object')
    unknown = set(data) - allowed
    if unknown:
        raise ValueError(f'unknown fields: {", ".join(sorted(str(key) for key in unknown))}')
    return dict(data)


def _integer(value, field, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'{field} must be an integer from {low} to {high}')
    return value


def _dates(result):
    for field in ('start_date', 'end_date'):
        value = result.get(field)
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError(f'{field} must be an ISO date YYYY-MM-DD')
        try:
            date.fromisoformat(value)
        except ValueError as error:
            raise ValueError(f'{field} must be a valid calendar date') from error
    if result['end_date'] <= result['start_date']:
        raise ValueError('end_date must follow start_date')
    result['location'] = clean_text(result.get('location'), 'location', 120)
    if not result['location']:
        raise ValueError('location is required')


def validate_client(data, partial=False):
    """Validate known client details and return only supplied keys.

    ``data`` is an object of name (<=120), email (<=254), phone (<=40),
    group_size (integer 1..20), vehicle_type (tent/car/rv), vehicle_length
    (integer 0..60 feet), arrival_time (HH:MM), or payment_reference
    (``test_`` plus 1..76 ASCII letters/digits/underscores/hyphens).
    Empty strings represent unknown optional text fields. ``partial=True``
    explicitly marks an update; neither mode invents missing client fields.
    """
    result = _mapping(data, CLIENT_FIELDS)
    limits = {'name':120, 'email':254, 'phone':40, 'address':1000, 'payment_reference':81, 'arrival_time':5}
    for field, maximum in limits.items():
        if field in result:
            result[field] = clean_text(result[field], field, maximum)
    if result.get('email') and not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', result['email']):
        raise ValueError('email must be a valid email address')
    if result.get('phone') and not re.fullmatch(r'[+0-9() .-]{3,40}', result['phone']):
        raise ValueError('phone must contain telephone characters')
    if result.get('payment_reference') and not re.fullmatch(r'test_[A-Za-z0-9_-]{1,76}', result['payment_reference']):
        raise ValueError('payment_reference must be a synthetic test_ reference')
    if result.get('arrival_time') and not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', result['arrival_time']):
        raise ValueError('arrival_time must use 24-hour HH:MM')
    if 'group_size' in result:
        _integer(result['group_size'], 'group_size', 1, 20)
    if 'vehicle_length' in result:
        _integer(result['vehicle_length'], 'vehicle_length', 0, 60)
    if 'vehicle_type' in result and result['vehicle_type'] not in VEHICLE_TYPES:
        raise ValueError('vehicle_type must be tent, car or rv')
    return result


def validate_watch(data):
    """Validate a watch with location, ISO dates, group size and vehicle details.

    Required: location (1..120 characters), start_date/end_date (YYYY-MM-DD,
    end after start), group_size (integer 1..20). Optional: vehicle_type
    (tent/car/rv, default car), vehicle_length (0..60 feet, default 0),
    preferences (<=1000 characters, default empty), and client (known client
    fields). Top-level group/vehicle values take precedence in client details.
    """
    allowed = {'location', 'start_date', 'end_date', 'group_size', 'vehicle_type', 'vehicle_length', 'preferences', 'client'}
    result = _mapping(data, allowed)
    _dates(result)
    result['group_size'] = _integer(result.get('group_size'), 'group_size', 1, 20)
    result.setdefault('vehicle_type', 'car')
    result.setdefault('vehicle_length', 0)
    details = {key:result[key] for key in ('group_size', 'vehicle_type', 'vehicle_length')}
    validate_client(details)
    result['preferences'] = clean_text(result.get('preferences', ''), 'preferences', 1000)
    result['client'] = validate_client(result.get('client', {}))
    result['client'].update(details)
    return result


def validate_offer(data):
    """Validate an opening exposed in the fake-provider inventory.

    Required: location and ISO start/end dates. Optional constraints:
    max_group_size (1..20, default 20), vehicle_types (nonempty unique list of
    tent/car/rv, default all), max_vehicle_length (0..60 feet, default 60),
    required_fields (unique known client keys, default name/email/payment_reference),
    scenario (one of SCENARIOS, default success), expires_at (finite UTC epoch
    seconds, default 4102444800). Unknown or invented required fields fail.
    """
    allowed = {'location', 'start_date', 'end_date', 'max_group_size', 'vehicle_types', 'max_vehicle_length', 'required_fields', 'scenario', 'expires_at'}
    result = _mapping(data, allowed)
    _dates(result)
    result.setdefault('max_group_size', 20)
    result.setdefault('vehicle_types', list(VEHICLE_TYPES))
    result.setdefault('max_vehicle_length', 60)
    result.setdefault('required_fields', ['name', 'email', 'payment_reference'])
    result.setdefault('scenario', 'success')
    result.setdefault('expires_at', 4102444800.0)
    _integer(result['max_group_size'], 'max_group_size', 1, 20)
    _integer(result['max_vehicle_length'], 'max_vehicle_length', 0, 60)
    for field, choices in [('vehicle_types', set(VEHICLE_TYPES)), ('required_fields', CLIENT_FIELDS)]:
        values = result[field]
        if not isinstance(values, list) or any(not isinstance(value, str) or value not in choices for value in values) or len(values) != len(set(values)):
            raise ValueError(f'{field} must be a list of unique supported values')
        result[field] = list(values)
    if not result['vehicle_types']:
        raise ValueError('vehicle_types must not be empty')
    if not isinstance(result['scenario'], str) or result['scenario'] not in SCENARIOS:
        raise ValueError('unsupported scenario')
    expires = result['expires_at']
    if isinstance(expires, bool) or not isinstance(expires, (int, float)):
        raise ValueError('expires_at must be a finite UTC epoch number')
    try:
        expires = float(expires)
    except OverflowError as error:
        raise ValueError('expires_at must be a finite UTC epoch number') from error
    if not math.isfinite(expires):
        raise ValueError('expires_at must be a finite UTC epoch number')
    result['expires_at'] = expires
    if result['scenario'] == 'missing_information' and 'arrival_time' not in result['required_fields']:
        result['required_fields'].append('arrival_time')
    return result
