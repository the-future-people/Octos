"""
The WhatsApp Cloud API, and nothing else.

Two calls: send_text and send_template. Each returns Meta's message id
(the wamid that delivery statuses will refer to) or raises WhatsAppError
with Meta's own code and reason. No window rules, no database: those
belong to whoever calls this, so this file stays small enough to trust.
"""
import logging
import time

import requests
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

from apps.core.phones import to_international

logger = logging.getLogger(__name__)

# The version Meta subscribed our webhook at (4 Nov 2026). Change it on
# purpose, after reading Meta's changelog, never as a side effect.
API_VERSION = 'v26.0'
TIMEOUT = 20

# A dropped connection to Meta (10 Nov 2026: 'Connection reset by peer' lost an
# Octos reply) gets two more tries before the message is marked failed. Only when
# the connection itself broke: an error from Meta, or a slow answer that Meta may
# already have acted on, is never retried — that could message the customer twice.
NETWORK_RETRY_DELAYS = (2, 5)   # seconds before the 2nd and 3rd try


class WhatsAppError(Exception):
    """Meta refused, or never answered. code is Meta's, or 'network'."""

    def __init__(self, code, message, details=''):
        self.code = str(code)
        self.message = message
        self.details = details
        super().__init__(f'{self.code}: {message}' + (f' ({details})' if details else ''))


def send_text(phone, body, reply_to=None):
    """
    Free text. Meta accepts it only inside the customer's 24-hour window.
    reply_to, a message's WhatsApp id, sends it as a quoted reply to that
    message, shown quoted on the customer's phone.
    """
    message = {'type': 'text', 'text': {'preview_url': False, 'body': body}}
    if reply_to:
        message['context'] = {'message_id': reply_to}
    return _send(phone, message)


def send_template(phone, name, language='en', params=(), header=None, url_suffixes=()):
    """
    An approved template, with its body's {{1}}, {{2}}… filled in order.
    header: a picture or document for a template that carries one (21 Nov
    2026), as ('image' | 'document', content, filename, mime): uploaded first.
    url_suffixes: the end of each link button's address, in button order
    (11 Dec 2026: the year-end card's "View your card" opens /y/<code>).
    """
    template = {'name': name, 'language': {'code': language}}
    components = []
    if header:
        kind, content, filename, mime = header
        media = {'id': upload_media(content, filename, mime)}
        if kind == 'document':
            media['filename'] = filename
        components.append({'type': 'header', 'parameters': [{'type': kind, kind: media}]})
    if params:
        components.append({
            'type': 'body',
            'parameters': [{'type': 'text', 'text': str(p)} for p in params],
        })
    for index, suffix in enumerate(url_suffixes or ()):
        components.append({'type': 'button', 'sub_type': 'url', 'index': str(index),
                           'parameters': [{'type': 'text', 'text': str(suffix)}]})
    if components:
        template['components'] = components
    return _send(phone, {'type': 'template', 'template': template})


def _send(phone, message):
    token = settings.WHATSAPP_ACCESS_TOKEN
    number_id = settings.WHATSAPP_PHONE_NUMBER_ID
    if not token or not number_id:
        raise ImproperlyConfigured('WhatsApp access token or phone number id is not set.')

    payload = {
        'messaging_product': 'whatsapp',
        'recipient_type': 'individual',
        # A customer with a WhatsApp username may have no number: then Meta's
        # user id goes in 'recipient' instead of a phone in 'to' (9 Nov 2026).
        **({'recipient': phone} if _is_user_id(phone) else {'to': _recipient(phone)}),
        **message,
    }
    attempts = len(NETWORK_RETRY_DELAYS) + 1
    for attempt in range(attempts):
        try:
            response = requests.post(
                f'https://graph.facebook.com/{API_VERSION}/{number_id}/messages',
                headers={'Authorization': f'Bearer {token}'},
                json=payload,
                timeout=TIMEOUT,
            )
            break
        except (requests.ConnectionError, requests.ConnectTimeout) as exc:
            if attempt == attempts - 1:
                raise WhatsAppError('network', str(exc)) from exc
            logger.warning(
                'WhatsApp send: connection broke (%s); trying again, %s of %s',
                exc, attempt + 2, attempts,
            )
            time.sleep(NETWORK_RETRY_DELAYS[attempt])
        except requests.RequestException as exc:
            raise WhatsAppError('network', str(exc)) from exc

    try:
        data = response.json()
    except ValueError:
        raise WhatsAppError(response.status_code, 'Meta answered with something that is not JSON')

    if 'error' in data:
        error = data['error']
        raise WhatsAppError(
            error.get('code', response.status_code),
            error.get('message', 'unknown error'),
            (error.get('error_data') or {}).get('details', ''),
        )

    try:
        return data['messages'][0]['id']
    except (KeyError, IndexError, TypeError):
        raise WhatsAppError(response.status_code, f'no message id in the answer: {data!r}')


def _recipient(phone):
    """
    The number as Meta wants it: international, digits only, no '+'.
    A number that isn't real is refused here, before Meta is asked.
    """
    international = to_international(phone or '')
    if not international:
        raise WhatsAppError('invalid_number', f'not a real phone number: {phone!r}')
    return international.lstrip('+')

def show_typing(wamid):
    """
    Mark a customer's message as read and show them "typing..." while Octos
    prepares a reply. WhatsApp removes it when the reply arrives or after
    25 seconds. Cosmetic: a failure is logged, never raised.
    """
    phone_id = settings.WHATSAPP_PHONE_NUMBER_ID
    token = settings.WHATSAPP_ACCESS_TOKEN
    if not (wamid and phone_id and token):
        return False
    try:
        response = requests.post(
            f'https://graph.facebook.com/{API_VERSION}/{phone_id}/messages',
            headers={'Authorization': f'Bearer {token}'},
            json={'messaging_product': 'whatsapp', 'status': 'read', 'message_id': wamid,
                  'typing_indicator': {'type': 'text'}},
            timeout=TIMEOUT,
        )
    except requests.RequestException:
        logger.warning('Could not show typing for %s', wamid, exc_info=True)
        return False
    if response.status_code != 200:
        logger.warning('Typing for %s refused: %s %s', wamid, response.status_code, response.text[:200])
        return False
    return True


def upload_media(content, filename, mime):
    """Upload a file to Meta for sending; returns its media id."""
    token = settings.WHATSAPP_ACCESS_TOKEN
    number_id = settings.WHATSAPP_PHONE_NUMBER_ID
    if not token or not number_id:
        raise ImproperlyConfigured('WhatsApp access token or phone number id is not set.')
    try:
        response = requests.post(
            f'https://graph.facebook.com/{API_VERSION}/{number_id}/media',
            headers={'Authorization': f'Bearer {token}'},
            data={'messaging_product': 'whatsapp', 'type': mime},
            files={'file': (filename, content, mime)},
            timeout=TIMEOUT * 3,
        )
    except requests.RequestException as exc:
        raise WhatsAppError('network', str(exc)) from exc
    try:
        data = response.json()
    except ValueError:
        raise WhatsAppError(response.status_code, 'Meta answered the upload with something that is not JSON')
    if 'error' in data:
        error = data['error']
        raise WhatsAppError(error.get('code', response.status_code), error.get('message', 'upload refused'))
    if not data.get('id'):
        raise WhatsAppError(response.status_code, f'no media id in the answer: {data!r}')
    return data['id']


def send_image(phone, content, filename, caption=''):
    """An image (a card), uploaded then sent, with a caption whose links can be tapped."""
    image = {'id': upload_media(content, filename, 'image/png')}
    if caption:
        image['caption'] = caption
    return _send(phone, {'type': 'image', 'image': image})


def send_buttons(phone, body, buttons, image=None, filename='card.png', footer=''):
    """
    A message with up to three reply buttons (the owner's Approve / Decline,
    18 Nov 2026), optionally under a picture. Inside the window only.
    buttons: [{'id': 'cut:approve:12', 'title': 'Approve'}]; Meta allows a
    title of 20 characters and a body of 1,024.
    """
    interactive = {
        'type': 'button',
        'body': {'text': body[:1024]},
        'action': {'buttons': [
            {'type': 'reply', 'reply': {'id': str(b['id'])[:256], 'title': str(b['title'])[:20]}}
            for b in buttons[:3]
        ]},
    }
    if image:
        interactive['header'] = {'type': 'image', 'image': {'id': upload_media(image, filename, 'image/png')}}
    if footer:
        interactive['footer'] = {'text': footer[:60]}
    return _send(phone, {'type': 'interactive', 'interactive': interactive})


def send_document(phone, content, filename, caption='', mime='application/pdf'):
    """A document (a proforma), uploaded then sent, with its file name and a caption."""
    document = {'id': upload_media(content, filename, mime), 'filename': filename}
    if caption:
        document['caption'] = caption
    return _send(phone, {'type': 'document', 'document': document})


def send_video(phone, content, filename, caption='', mime='video/mp4'):
    """A video (25 Nov 2026): plays in the chat. WhatsApp takes MP4 or 3GPP up to 16 MB."""
    video = {'id': upload_media(content, filename, mime)}
    if caption:
        video['caption'] = caption
    return _send(phone, {'type': 'video', 'video': video})


def _is_user_id(value):
    """Meta's business-scoped user id (GH.1114480144784115), not a phone number."""
    import re
    return bool(re.match(r'^[A-Z]{2}\.[A-Za-z0-9]+$', value or ''))
