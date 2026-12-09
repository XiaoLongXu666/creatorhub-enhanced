"""Note access context from collected sources, never from a comment author's profile."""
import json


def note_context(source, work_id):
    if source is None or source.platform != 'xhs':
        return {}
    state = json.loads(source.comment_read_state or '{}')
    saved = state.get('note_contexts', {}).get(work_id)
    if isinstance(saved, dict) and saved.get('work_id') == work_id:
        return saved
    # A creator watch's token grants access to the profile, not its notes.
    if getattr(source, 'kind', '') == 'user':
        return {}
    if str(getattr(source, 'item_id', '') or getattr(source, 'aweme_id', '')) != work_id:
        return {}
    token = getattr(source, 'xsec_token', '') or ''
    origin = getattr(source, 'xsec_source', '') or ''
    if not origin and getattr(source, 'raw_json', ''):
        from .extract import parse_note_brief
        try:
            raw = parse_note_brief(json.loads(source.raw_json)) or {}
            if raw.get('note_id') == work_id and raw.get('xsec_token') == token:
                origin = raw.get('xsec_source', '')
        except (ValueError, TypeError):
            pass
    return {'work_id': work_id, 'xsec_token': token, 'xsec_source': origin or 'pc_feed'}


def remember_note_context(source, work_id, token, origin):
    """Small per-watch map in existing read metadata; no new table or scheduler."""
    state = json.loads(source.comment_read_state or '{}')
    state.setdefault('note_contexts', {})[work_id] = {
        'work_id': work_id, 'xsec_token': token or '', 'xsec_source': origin or 'pc_feed'}
    source.comment_read_state = json.dumps(state, ensure_ascii=False)
