"""Bind a native encrypted POST to its observed SDK inputs, without replaying it."""
import hashlib
from pathlib import Path
import re
import uuid

# Public encryption key in the native MessageShortLinkService, not an account secret.
_PUBLIC_KEY = ('MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQDTIVVdZ4E+rOAQ3CfnKrFIdqm2ccfVj'
               'TycIGTNYPfp95rTeZZXs1obdlTYJyVAinFUnVreEedLvx7Dm1Se0yEWr/1PawPyycRNkfh'
               'BV7FZqKIlFQkW4nFsyC3I/WI4XloByDt4TBOUYqHdRdR9luu09QaMQrPehZASOgNWWp5a7QIDAQAB')
_SCRIPT = Path(__file__).with_name('xhs_native_envelope.js').read_text()


class NativeDmEnvelope:
    def __init__(self, sender_uid, recipient_uid, text):
        self.sender, self.recipient, self.text = sender_uid, recipient_uid, text
        self.key = 'creatorhub_im_' + uuid.uuid4().hex
        self.page = None
        self.approved = None
        self.used = False
        self.ack_evidence = ()

    async def install(self, page):
        self.page = page
        try:
            await page.evaluate(_SCRIPT, {'key': self.key, 'publicKey': _PUBLIC_KEY}, isolated_context=False)
        except Exception:
            raise ValueError('xhs_native_envelope_observer_unavailable') from None

    @staticmethod
    def digest(body):
        if (not isinstance(body, dict) or set(body) != {'message'}
                or not isinstance(body['message'], str) or not 0 < len(body['message']) <= 65536):
            raise ValueError('xhs_native_encrypted_body_invalid')
        return hashlib.sha256(body['message'].encode('utf-8')).hexdigest()

    async def verify(self, body):
        digest = self.digest(body)
        if self.used or self.approved is not None:
            raise ValueError('xhs_native_message_already_reserved')
        try:
            m = await self.page.evaluate('([key, body]) => window[key].claim(body)',
                                        [self.key, body['message']], isolated_context=False)
        except Exception:
            raise ValueError('xhs_native_ciphertext_unbound') from None
        if (not self.sender or self.sender == self.recipient or m.get('sender') != self.sender
                or m.get('receiver') != self.recipient or m.get('text') != self.text
                or m.get('content_type') != 1 or m.get('group_chat') is not False
                or not isinstance(m.get('client_id'), str) or not m['client_id']):
            raise ValueError('xhs_native_encrypted_target_mismatch')
        self.approved = (digest, m)

    def take(self, body):
        digest = self.digest(body)
        if self.used or self.approved is None or self.approved[0] != digest:
            raise ValueError('xhs_native_message_not_reserved_or_duplicate')
        self.used = True
        m = self.approved[1]
        self.approved = None
        return m

    async def decode_ack(self, raw):
        try:
            return await self.page.evaluate('([key, raw]) => window[key].ack(raw)',
                                             [self.key, raw], isolated_context=False)
        except Exception:
            raise ValueError('xhs_native_ack_unreadable') from None

    async def close(self):
        if self.page is not None:
            try:
                await self.page.evaluate('key => window[key]?.dispose()', self.key, isolated_context=False)
            except Exception:
                pass
        self.approved = None


def _refusal(code, message, stage):
    # Keep the platform's human-readable restriction, never its request/session data.
    hint = ' '.join(message.split())[:160] if isinstance(message, str) else ''
    if re.search(r'https?://|cookie|token|authorization|bearer|session|密码', hint, re.I):
        hint = ''
    return f'platform_refused:code={code}:stage={stage}' + (':' + hint if hint else '')


async def native_ack(payload, envelope, client_id):
    """Return acceptance/rejection evidence; history is still needed for success."""
    if not isinstance(payload, dict):
        return 'uncertain', '', 'xhs_native_ack_missing'
    code = payload.get('code')
    envelope.ack_evidence = ('native_http_business_code:' + str(code),)
    if code is None or isinstance(code, bool):
        return 'uncertain', '', 'xhs_native_ack_missing_code'
    if code not in (0, '0') or payload.get('success') is False:
        return 'rejected', '', _refusal(code, payload.get('msg') or payload.get('message'), 'http_body')
    data = payload.get('data') or {}
    if not isinstance(data, dict):
        return 'uncertain', '', 'xhs_native_ack_invalid'
    # The native SDK applies toCamelCase after HTTP. Playwright sees the
    # original snake_case wire response, not the SDK's transformed object.
    for wire, sdk in (('message_id', 'messageId'), ('chat_ack', 'chatAck')):
        if wire in data and sdk in data and data[wire] != data[sdk]:
            return 'uncertain', '', 'xhs_native_ack_alias_conflict'
    mid = str(data.get('message_id') or data.get('messageId') or '')
    raw_ack = data.get('chat_ack') or data.get('chatAck')
    if not raw_ack:
        return 'submitted', mid, 'accepted_not_confirmed'
    ack = await envelope.decode_ack(raw_ack)
    envelope.ack_evidence += ('native_chat_ack_code:' + str(ack.get('code')),
                             'native_chat_ack_ok:' + str(ack.get('message') == 'ok'))
    if ack.get('client_id') != client_id or not client_id:
        return 'uncertain', mid, 'xhs_native_ack_client_mismatch'
    if ack.get('code') is None or isinstance(ack.get('code'), bool):
        return 'uncertain', mid, 'xhs_native_ack_missing_code'
    if ack.get('code') != 0:
        # The native SDK treats msg=ok as acceptance. Contradictory fields
        # require reconciliation, not an invented successful/failed result.
        if ack.get('message') == 'ok':
            return 'uncertain', mid, 'xhs_native_ack_contradictory'
        return 'rejected', '', _refusal(ack.get('code'), ack.get('message'), 'chat_ack')
    if ack.get('message') != 'ok':
        return 'uncertain', mid, 'xhs_native_ack_not_confirmed'
    ack_mid = str(ack.get('message_id') or '')
    if mid and ack_mid and mid != ack_mid:
        return 'uncertain', mid, 'xhs_native_ack_message_mismatch'
    return 'submitted', ack_mid or mid, 'accepted_not_confirmed'
