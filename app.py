import os
from flask import Flask, render_template, request
from flask_socketio import SocketIO, join_room, emit

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'secret-key-12345')

# geventを使用してWebSocketを安定動作させる
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='gevent')

@app.route('/')
def index():
    return render_template('index.html')

@socketio.on('join')
def on_join(data):
    room = data['room']
    join_room(room)
    # 自分以外の部屋にいるメンバーに「誰かが入室した」と通知
    emit('user_joined', {'sid': request.sid}, to=room, include_self=False)

@socketio.on('signal')
def on_signal(data):
    # WebRTCの接続情報（Offer / Answer / ICE Candidate）を相手へ中継
    room = data['room']
    emit('signal', data, to=room, include_self=False)

@socketio.on('chat_message')
def on_chat_message(data):
    # 文字チャットを部屋の全員に送信
    room = data['room']
    emit('chat_message', {
        'sender': data['sender'],
        'message': data['message']
    }, to=room)

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    socketio.run(app, host='0.0.0.0', port=port)