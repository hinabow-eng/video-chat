import os
from flask import Flask, render_template, request
from flask_socketio import SocketIO, join_room, emit

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'secret-key-12345')

# geventを使用してWebSocketを安定動作させる
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='gevent')

DUO_MAX = 2          # 「2人でチャット」の最大人数
PARTY_MAX = 0        # 「みんなでチャット」の最大人数(配信者ふくむ)。0なら制限なし
HOST_GRACE_SEC = 30  # 配信者の通信が切れたとき、部屋を閉じずに待つ秒数
WORD_MAX = 30        # 合言葉の最大文字数
MESSAGE_MAX = 500    # 1メッセージの最大文字数

# 部屋の記録(サーバーのメモリ上に保持)
# key は (mode, 合言葉)。mode は 'duo'(2人) か 'party'(みんな)
rooms = {}
sid_info = {}   # {sid: (key, client_id)}


def channel(key):
    return f'{key[0]}:{key[1]}'


def is_host(key, client_id):
    return key[0] == 'party' and rooms[key]['host'] == client_id


def host_sid(key):
    room = rooms[key]
    member = room['members'].get(room['host'])
    return member['sid'] if member else None


def room_state(key):
    """画面に出す情報(人数、カメラと音声のON/OFF)"""
    room = rooms[key]
    media = {
        m['sid']: {'cam': m['cam'], 'mic': m['mic']}
        for cid, m in room['members'].items()
        if key[0] == 'duo' or cid == room['host']
    }
    return {
        'count': len(room['members']),
        'hostId': host_sid(key) if key[0] == 'party' else None,
        'media': media,
    }


def send_state(key):
    if key in rooms:
        socketio.emit('room_state', room_state(key), to=channel(key))


def announce_left(key, sid):
    """映像をつないでいた相手に、いなくなったことを知らせる"""
    target = channel(key) if key[0] == 'duo' else host_sid(key)
    if target and target != sid:
        socketio.emit('peer_left', {'id': sid}, to=target, skip_sid=sid)


def remove_member(sid):
    key, client_id = sid_info.pop(sid, (None, None))
    if key is None or key not in rooms:
        return None, None
    member = rooms[key]['members'].get(client_id)
    if member and member['sid'] == sid:
        del rooms[key]['members'][client_id]
    return key, client_id


def close_party(key):
    """みんなの部屋を閉じて、残っている全員に知らせる"""
    room = rooms.pop(key, None)
    if not room:
        return
    for member in room['members'].values():
        sid_info.pop(member['sid'], None)
    socketio.emit('room_closed', to=channel(key))
    socketio.close_room(channel(key))


def close_if_host_missing(key, room, absence):
    socketio.sleep(HOST_GRACE_SEC)
    # 待っている間に配信者が戻っていたら何もしない
    if rooms.get(key) is room and room['absence'] == absence and host_sid(key) is None:
        close_party(key)


@app.route('/')
def index():
    return render_template('index.html')


@socketio.on('join')
def on_join(data):
    mode = data.get('mode')
    action = data.get('action')   # create / join / rejoin(通信が切れた後の自動復帰)
    word = str(data.get('room', '')).strip()
    client_id = str(data.get('clientId') or '')
    if (mode not in ('duo', 'party') or action not in ('create', 'join', 'rejoin')
            or not word or len(word) > WORD_MAX or not client_id
            or request.sid in sid_info):
        return {'ok': False, 'reason': 'invalid'}

    key = (mode, word)
    room = rooms.get(key)

    if room is None:
        can_create = action == 'create' or (
            action == 'rejoin' and (mode == 'duo' or data.get('wasHost')))
        if not can_create:
            return {'ok': False, 'reason': 'not_found'}
    else:
        returning = client_id in room['members'] or is_host(key, client_id)
        if action == 'create' and not returning:
            return {'ok': False, 'reason': 'taken'}
        limit = DUO_MAX if mode == 'duo' else PARTY_MAX
        if limit and not returning and len(room['members']) >= limit:
            return {'ok': False, 'reason': 'full'}

    if room is None:
        room = rooms[key] = {
            'host': client_id, 'members': {}, 'names': {}, 'next': 1, 'absence': 0}

    # 名前はサーバーが決める(なりすまし防止)
    if client_id not in room['names']:
        if is_host(key, client_id):
            room['names'][client_id] = '配信者'
        else:
            room['names'][client_id] = f"ペンギン{room['next']}号"
            room['next'] += 1

    old = room['members'].get(client_id)
    room['members'][client_id] = {'sid': request.sid, 'cam': False, 'mic': False}
    sid_info[request.sid] = (key, client_id)
    if old:
        # 同じ人の古い接続を片付ける
        sid_info.pop(old['sid'], None)
        socketio.server.leave_room(old['sid'], channel(key), namespace='/')
        emit('replaced', to=old['sid'])
        announce_left(key, old['sid'])

    join_room(channel(key))

    host = is_host(key, client_id)
    others = [m['sid'] for m in room['members'].values() if m['sid'] != request.sid]
    if mode == 'duo':
        emit('peer_joined', {'id': request.sid}, to=channel(key), include_self=False)
    elif not host and host_sid(key):
        emit('peer_joined', {'id': request.sid}, to=host_sid(key))
    send_state(key)
    return {
        'ok': True,
        'role': 'duo' if mode == 'duo' else ('host' if host else 'guest'),
        'name': room['names'][client_id],
        'peers': others if host else [],   # 配信者は、すでにいる人へ映像を送り始める
        'state': room_state(key),
    }


@socketio.on('leave')
def on_leave():
    leave_current(request.sid, explicit=True)
    return {'ok': True}


@socketio.on('disconnect')
def on_disconnect(*args):
    leave_current(request.sid, explicit=False)


def leave_current(sid, explicit):
    key, client_id = remove_member(sid)
    if key is None:
        return
    room = rooms[key]
    if explicit:
        socketio.server.leave_room(sid, channel(key), namespace='/')
    if is_host(key, client_id):
        if explicit:
            close_party(key)
            return
        room['absence'] += 1
        socketio.start_background_task(close_if_host_missing, key, room, room['absence'])
    elif key[0] == 'duo' and not room['members']:
        del rooms[key]
        return
    announce_left(key, sid)
    send_state(key)


@socketio.on('signal')
def on_signal(data):
    # WebRTCの接続情報を、指定された相手だけに中継する
    if request.sid not in sid_info:
        return
    key, _ = sid_info[request.sid]
    target = data.get('to')
    if target not in sid_info or sid_info[target][0] != key:
        return
    # みんなの部屋では、配信者と参加者の間だけ(参加者どうしの映像・音声は不可)
    if key[0] == 'party' and host_sid(key) not in (request.sid, target):
        return
    emit('signal', {
        'from': request.sid,
        'type': data.get('type'),
        'description': data.get('description'),
        'candidate': data.get('candidate'),
    }, to=target)


@socketio.on('media_state')
def on_media_state(data):
    # カメラと音声のON/OFFを部屋に知らせる
    if request.sid not in sid_info:
        return
    key, client_id = sid_info[request.sid]
    if key[0] == 'party' and not is_host(key, client_id):
        return
    member = rooms[key]['members'][client_id]
    member['cam'] = bool(data.get('cam'))
    member['mic'] = bool(data.get('mic'))
    send_state(key)


@socketio.on('chat_message')
def on_chat_message(data):
    if request.sid not in sid_info:
        return
    key, client_id = sid_info[request.sid]
    message = str(data.get('message', '')).strip()[:MESSAGE_MAX]
    if not message:
        return
    emit('chat_message', {
        'from': request.sid,
        'name': rooms[key]['names'][client_id],
        'host': is_host(key, client_id),
        'message': message,
    }, to=channel(key))


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    socketio.run(app, host='0.0.0.0', port=port)
