"""Identity/relationship enrichment only; no lookup by nickname or DM permission."""
from .interaction import UserRef


def identifier(value):
    return str(value).strip() if isinstance(value, (str, int)) and not isinstance(value, bool) else ''


def author_fields(platform, user, source):
    user = user if isinstance(user, dict) else {}
    def first(*keys):
        return next((identifier(user[k]) for k in keys if identifier(user.get(k))), '')
    if platform == 'douyin':
        uid = first('uid', 'user_id')
        uid = uid if uid.isascii() and uid.isdecimal() else ''
        sec = first('sec_uid', 'secUid', 'sec_user_id', 'secUserId')
        display = first('unique_id', 'short_id')
        profile = f'https://www.douyin.com/user/{sec}' if sec else ''
    elif platform == 'tiktok':
        from .tiktok.urls import profile_url
        uid, sec = first('uid', 'id'), first('secUid', 'sec_uid')
        display = first('uniqueId', 'unique_id')
        profile = profile_url(display) if display else ''
    elif platform == 'xhs':
        uid, sec = first('user_id', 'userid', 'id'), ''
        display = first('red_id', 'redId', 'red_id_str')
        profile = f'https://www.xiaohongshu.com/user/profile/{uid}' if uid else ''
    else:
        uid = sec = display = profile = ''
    return {'user_uid': uid or None, 'user_sec_uid': sec,
            'user_display_id': display or None, 'user_profile_url': profile or None,
            'identity_source': source,
            # Observed author != verified message recipient.
            'identity_status': 'observed' if uid or sec else 'pending'}


def user_ref(row):
    return UserRef(row.platform, uid=getattr(row, 'user_uid', None) or '',
                   sec_uid=(getattr(row, 'user_sec_uid', '') or '') if row.platform in {'douyin', 'tiktok'} else '',
                   display_id=getattr(row, 'user_display_id', None) or '',
                   profile_url=getattr(row, 'user_profile_url', None) or '')


def relation_fields(raw):
    root = identifier(raw.get('root_comment_id') or raw.get('root_id'))
    return {'root_comment_id': root or None}
