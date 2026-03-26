"""
=============================================================
  WEBCAM STREAMER - Servidor Flask (Compatível com Render)
=============================================================
"""

import os
import base64
import time
import threading
import uuid
import logging
from datetime import datetime
from flask import Flask, render_template, request, jsonify, Response
from flask_socketio import SocketIO, emit, join_room
from flask_cors import CORS

# Configuração de logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "webcam-streamer-secret-key-2024")
app.config['SESSION_COOKIE_SAMESITE'] = 'None'
app.config['SESSION_COOKIE_SECURE'] = True

# Configurar CORS
CORS(app, resources={r"/*": {"origins": "*"}})

# Configuração do SocketIO - usando eventlet
socketio = SocketIO(
    app,
    cors_allowed_origins="*",
    async_mode="eventlet",
    max_http_buffer_size=20 * 1024 * 1024,
    ping_timeout=60,
    ping_interval=25,
    logger=True,
    engineio_logger=True
)

# Armazenamento de cameras
cameras = {}
cameras_lock = threading.Lock()
viewers_room = "viewers"


def get_camera_info(camera_id):
    with cameras_lock:
        return cameras.get(camera_id, None)


def update_camera(camera_id, data):
    with cameras_lock:
        if camera_id not in cameras:
            cameras[camera_id] = {
                "id": camera_id,
                "name": data.get("name", f"Camera {camera_id[:8]}"),
                "connected": True,
                "connected_at": datetime.now().strftime("%H:%M:%S"),
                "last_frame": None,
                "last_frame_time": None,
                "fps": 0,
                "frame_count": 0,
                "frame_rate": 0,
                "socket_id": data.get("socket_id", ""),
                "resolution": {"width": 640, "height": 480},
                "audio_enabled": False,
            }
            logger.info(f"Nova camera registrada: {camera_id}")

        cam = cameras[camera_id]

        if "frame" in data and data["frame"]:
            now = time.time()
            if cam["last_frame_time"]:
                elapsed = now - cam["last_frame_time"]
                if elapsed > 0:
                    cam["fps"] = round(1.0 / elapsed, 1)
                    cam["frame_rate"] = int(cam["fps"])

            cam["last_frame"] = data["frame"]
            cam["last_frame_time"] = now
            cam["frame_count"] += 1

        if "name" in data and data["name"]:
            cam["name"] = data["name"]

        if "resolution" in data:
            cam["resolution"] = data["resolution"]

        cam["connected"] = True


def remove_camera(camera_id):
    with cameras_lock:
        if camera_id in cameras:
            cameras[camera_id]["connected"] = False
            cameras[camera_id]["fps"] = 0
            logger.info(f"Camera desconectada: {camera_id}")


def get_all_cameras_info():
    with cameras_lock:
        result = []
        for cam_id, cam in cameras.items():
            result.append({
                "id": cam_id,
                "name": cam["name"],
                "connected": cam["connected"],
                "connected_at": cam["connected_at"],
                "fps": cam["fps"],
                "frame_rate": cam["frame_rate"],
                "frame_count": cam["frame_count"],
                "has_frame": cam["last_frame"] is not None,
                "resolution": cam["resolution"],
                "audio_enabled": cam.get("audio_enabled", False),
            })
        return result


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/camera")
def camera_page():
    return render_template("camera.html")


@app.route("/api/cameras")
def api_cameras():
    cameras_info = get_all_cameras_info()
    logger.info(f"API chamada - {len(cameras_info)} cameras")
    return jsonify({"cameras": cameras_info})


@app.route("/api/cameras/<camera_id>/snapshot")
def api_snapshot(camera_id):
    cam = get_camera_info(camera_id)
    if cam and cam.get("last_frame"):
        img_data = base64.b64decode(cam["last_frame"])
        return Response(img_data, mimetype="image/jpeg")
    return jsonify({"error": "Camera not found"}), 404


@app.route("/api/cameras/<camera_id>/toggle-audio", methods=["POST"])
def api_toggle_audio(camera_id):
    with cameras_lock:
        if camera_id in cameras:
            cameras[camera_id]["audio_enabled"] = not cameras[camera_id].get("audio_enabled", False)
            return jsonify({"audio_enabled": cameras[camera_id]["audio_enabled"]})
    return jsonify({"error": "Camera not found"}), 404


@socketio.on("connect")
def on_connect():
    logger.info(f"Cliente conectado: {request.sid}")
    emit("connected", {"sid": request.sid})


@socketio.on("disconnect")
def on_disconnect():
    socket_id = request.sid
    logger.info(f"Cliente desconectado: {socket_id}")

    with cameras_lock:
        for cam_id, cam in list(cameras.items()):
            if cam.get("socket_id") == socket_id and cam.get("connected"):
                cam["connected"] = False
                cam["fps"] = 0
                socketio.emit("camera_disconnected", {
                    "id": cam_id,
                    "name": cam["name"]
                }, room=viewers_room)


@socketio.on("join_viewer")
def on_join_viewer():
    join_room(viewers_room)
    logger.info(f"Visualizador entrou: {request.sid}")
    emit("viewer_joined", {"status": "ok"})

    cameras_list = get_all_cameras_info()
    if cameras_list:
        emit("cameras_list", {"cameras": cameras_list})


@socketio.on("camera_connect")
def on_camera_connect(data):
    camera_id = data.get("camera_id")
    if not camera_id:
        camera_id = str(uuid.uuid4())

    data["socket_id"] = request.sid
    update_camera(camera_id, data)
    cam_info = get_camera_info(camera_id)

    logger.info(f"Camera conectada: {camera_id}")

    socketio.emit("camera_connected", {
        "id": camera_id,
        "name": cam_info["name"],
        "connected_at": cam_info["connected_at"],
        "connected": True,
        "fps": 0,
        "frame_count": 0,
        "resolution": cam_info["resolution"],
    }, room=viewers_room)

    emit("camera_registered", {"camera_id": camera_id})


@socketio.on("camera_disconnect")
def on_camera_disconnect(data):
    camera_id = data.get("camera_id")
    if camera_id:
        remove_camera(camera_id)
        socketio.emit("camera_disconnected", {
            "id": camera_id,
            "name": camera_id
        }, room=viewers_room)


@socketio.on("camera_frame")
def on_camera_frame(data):
    camera_id = data.get("camera_id")
    if not camera_id:
        return

    frame_data = data.get("frame")
    if not frame_data:
        return

    update_camera(camera_id, {
        "frame": frame_data,
        "name": data.get("name", ""),
        "resolution": {
            "width": data.get("width", 640),
            "height": data.get("height", 480)
        }
    })

    cam_info = get_camera_info(camera_id)

    socketio.emit("camera_frame", {
        "camera_id": camera_id,
        "name": cam_info["name"],
        "frame": frame_data,
        "fps": cam_info["fps"],
        "frame_rate": cam_info["frame_rate"],
        "width": data.get("width", 640),
        "height": data.get("height", 480),
        "timestamp": time.time(),
    }, room=viewers_room)


@socketio.on("request_cameras")
def on_request_cameras():
    cameras_list = get_all_cameras_info()
    logger.info(f"Cliente solicitou cameras - {len(cameras_list)} encontradas")
    emit("cameras_list", {"cameras": cameras_list})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    host = os.environ.get("HOST", "0.0.0.0")
    debug = os.environ.get("DEBUG", "false").lower() == "true"

    print("=" * 60)
    print("  WebCam Streamer - Servidor Flask")
    print("=" * 60)
    print(f"  Servidor rodando em: http://{host}:{port}")
    print("=" * 60)

    socketio.run(app, host=host, port=port, debug=debug)