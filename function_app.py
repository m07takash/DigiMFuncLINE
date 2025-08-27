import os
import json
import logging
from typing import Optional, List

import azure.functions as func
import requests

# --- LINE SDK v3 ---
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    Configuration, ApiClient, MessagingApi,
    ReplyMessageRequest, TextMessage
)
from linebot.v3.webhooks import MessageEvent, TextMessageContent

# ===== env =====
CHANNEL_SECRET = os.environ["LINE_CHANNEL_SECRET"]
ACCESS_TOKEN   = os.environ["LINE_CHANNEL_ACCESS_TOKEN"]
BOT_API_URL = os.environ["BOT_API_URL"]
AGENT_NAME  = os.environ["AGENT_NAME"]
AGENT_FILE  = os.environ["AGENT_FILE"]
TIMEOUT_SETTING = os.environ["TIMEOUT_SETTING"]
STREAM_MODE = os.environ["STREAM_MODE"]
SAVE_DIGEST = os.environ["SAVE_DIGEST"]
META_SEARCH = os.environ["META_SEARCH"]
RAG_QUERY_GENE = os.environ["RAG_QUERY_GENE"]

SERVICE_ID  = "Curl"

# LINE clients
handler = WebhookHandler(CHANNEL_SECRET)
configuration = Configuration(access_token=ACCESS_TOKEN)

app = func.FunctionApp(http_auth_level=func.AuthLevel.ANONYMOUS)

# フラグをBool型で返す
def convert_flg(flg="N"):
    if flg == "Y":
        return True
    else:
        return False

@app.route(route="linewebhook", methods=["POST"])
def line_webhook(req: func.HttpRequest) -> func.HttpResponse:
    """LINE Webhook 入口：署名検証→イベント分配"""
    signature = req.headers.get("x-line-signature", "")
    body = req.get_body().decode("utf-8")

    try:
        handler.handle(body, signature)  # 署名検証 + イベントディスパッチ
    except InvalidSignatureError:
        logging.warning("Invalid signature. Check LINE_CHANNEL_SECRET.")
        return func.HttpResponse("Invalid signature", status_code=400)

    return func.HttpResponse(status_code=200)

# ---------- event handlers ----------

@handler.add(MessageEvent, message=TextMessageContent)
def on_text(event: MessageEvent):
    """ユーザーのテキストを外部APIに投げ、その response をそのまま返信"""
    user_text = event.message.text

    # セッション識別に userId / groupId / roomId のいずれかを使う
    src = getattr(event, "source", None)
    user_id = getattr(src, "user_id", None) if src else None
    group_id = getattr(src, "group_id", None) if src else None
    room_id = getattr(src, "room_id", None) if src else None
    session_id = AGENT_NAME+"_"+user_id

    payload = {
        "service_info": {"SERVICE_ID": SERVICE_ID, "SERVICE_DATA": {}},
        "user_info": {"USER_ID": user_id or "LINE_USER", "USER_DATA": {}},
        "session_id": str(session_id),
        "session_name": f"(User:{user_id or 'LINE_USER'})API実行",
        "user_input": user_text,
        "situation": {},
        "agent_file": AGENT_FILE,
        "execution": {
            "STREAM_MODE": convert_flg(STREAM_MODE),
            "SAVE_DIGEST": convert_flg(SAVE_DIGEST),
            "META_SEARCH": convert_flg(META_SEARCH),
            "RAG_QUERY_GENE": convert_flg(RAG_QUERY_GENE)            
        }
    }

    # 外部 API 呼び出し
    try:
        resp = requests.post(
            BOT_API_URL,
            json=payload,
            timeout=int(TIMEOUT_SETTING)
        )
        resp.raise_for_status()

        # JSON を期待。JSON でない場合はテキストで受ける
        reply_text = None
        try:
            data = resp.json()
            reply_text = data.get("response")
            if reply_text is None:
                reply_text = json.dumps(data, ensure_ascii=False)
        except ValueError:
            reply_text = resp.text

    except requests.Timeout:
        reply_text = "（少し時間がかかっています。もう一度お試しください）"
    except Exception as e:
        logging.exception("Error calling BOT_API_URL")
        reply_text = f"エラーが発生しました: {e}"

    # 返信
    messages = _split_for_line(reply_text)
    with ApiClient(configuration) as api_client:
        MessagingApi(api_client).reply_message(
            ReplyMessageRequest(
                reply_token=event.reply_token,
                messages=[TextMessage(text=m) for m in messages]
            )
        )

# ---------- helpers ----------

def _split_for_line(text: str, limit: int = 4500, max_parts: int = 5) -> List[str]:
    """
    LINE のテキスト上限を大きめに見積もって安全に分割。
    ※ 正確なカウントは UTF-16 コードユニット基準だが、
       ここではおおまかに分割する（上限はドキュメントに準拠）。"""
    if not text:
        return ["(空の応答)"]
    parts = []
    s = text
    while s and len(parts) < max_parts:
        parts.append(s[:limit])
        s = s[limit:]
    return parts
