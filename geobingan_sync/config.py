"""
配置檔案 - 從環境變數載入 geoBingAn API 認證資訊

使用方式：
1. 複製 .env.example 為 .env
2. 填入實際的認證資訊
3. 執行腳本會自動載入 .env

⚠️ 注意：.env 檔案包含敏感資訊，請勿提交到 Git
"""

import os
from pathlib import Path
from dotenv import load_dotenv

# 載入 .env 檔案
from geobingan_sync import REPO_ROOT, numeric_setting
env_path = REPO_ROOT / '.env'
load_dotenv(env_path)

# JWT Token（會自動刷新）
JWT_TOKEN = os.environ.get('JWT_TOKEN', '')

# Refresh Token（用於自動刷新 access token，有效期 7 天）
REFRESH_TOKEN = os.environ.get('REFRESH_TOKEN', '')

# 用戶資訊
USER_EMAIL = os.environ.get('USER_EMAIL', '')
USER_ID = os.environ.get('USER_ID', '')

# 群組資訊
GROUP_ID = os.environ.get('GROUP_ID', '')
GROUP_NAME = os.environ.get('GROUP_NAME', '')

# API 設定
GEOBINGAN_BASE_URL = os.environ.get('GEOBINGAN_BASE_URL', 'https://riskmap.today')
GEOBINGAN_API_URL = os.environ.get('GEOBINGAN_API_URL', 'https://riskmap.today/api/reports/construction-reports/upload/')
GEOBINGAN_REFRESH_URL = os.environ.get('GEOBINGAN_REFRESH_URL', 'https://riskmap.today/api/auth/auth/refresh_token/')

# Google Drive 設定
GOOGLE_CREDENTIALS = os.environ.get('GOOGLE_CREDENTIALS', './credentials.json')
SHARED_DRIVE_ID = os.environ.get('SHARED_DRIVE_ID', '')

# ClickUp
CLICKUP_TOKEN = os.environ.get('CLICKUP_TOKEN', '')
HEALTHCHECK_CLICKUP_TASK_ID = os.environ.get('HEALTHCHECK_CLICKUP_TASK_ID', '')
# error 級告警要 @ 的 ClickUp user id（留空=不 @）；ClickUp 只對被 @ 的人推播，純留言沒人看得到
ALERT_MENTION_USER_ID = os.environ.get('ALERT_MENTION_USER_ID', '')

# Email 告警（唯一實測會推播到手機的通道）。健康檢查由 launchd 自行執行、沒有互動
# session，必須自己會寄信，故用 Gmail SMTP + 應用程式密碼（個人帳號設定）。
ALERT_EMAIL_TO = os.environ.get('ALERT_EMAIL_TO', '')
ALERT_EMAIL_FROM = os.environ.get('ALERT_EMAIL_FROM', '')
ALERT_SMTP_HOST = os.environ.get('ALERT_SMTP_HOST', 'smtp.gmail.com')
ALERT_SMTP_PORT = numeric_setting('ALERT_SMTP_PORT', '465', int)
ALERT_SMTP_PASSWORD = os.environ.get('ALERT_SMTP_PASSWORD', '')

# 通知設定
LINE_NOTIFY_TOKEN = os.environ.get('LINE_NOTIFY_TOKEN', '')
ENABLE_MACOS_NOTIFY = os.environ.get('ENABLE_MACOS_NOTIFY', 'true').lower() == 'true'

# 同步設定
DAYS_AGO = numeric_setting('DAYS_AGO', '7', int)
MAX_UPLOADS = numeric_setting('MAX_UPLOADS', '0', int)
DELAY_BETWEEN_UPLOADS = numeric_setting('DELAY_BETWEEN_UPLOADS', '2', float)

# 解析預算守門（後端解析成本受 OpenAI 專案花費上限硬性節制；9/14 一次傳 178 份即打爆）
COST_PER_REPORT_USD = numeric_setting('COST_PER_REPORT_USD', '0.3', float)   # 單筆解析估算成本
# 後端解析的真實限制＝每日上限（2026-09-16 確認 US$20，約 66 份）。上傳與手動
# retry-parse 吃同一份日額度，兩者都要計入。
DAILY_BUDGET_USD = numeric_setting('DAILY_BUDGET_USD', '20', float)
BUDGET_CONFIRM_USD = numeric_setting('BUDGET_CONFIRM_USD', '15', float)      # 單次上傳估算超過此值需 --yes


def update_jwt_token(new_token: str, new_refresh_token: str = None):
    """
    更新 .env 檔案中的 JWT Token

    Args:
        new_token: 新的 access token
        new_refresh_token: 新的 refresh token（可選）
    """
    global JWT_TOKEN, REFRESH_TOKEN

    if not env_path.exists():
        print("警告：.env 檔案不存在，無法更新 Token")
        return

    content = env_path.read_text(encoding='utf-8')

    # 更新 JWT_TOKEN
    import re
    content = re.sub(
        r'^JWT_TOKEN=.*$',
        f'JWT_TOKEN={new_token}',
        content,
        flags=re.MULTILINE
    )
    JWT_TOKEN = new_token

    # 更新 REFRESH_TOKEN（如果提供）
    if new_refresh_token:
        content = re.sub(
            r'^REFRESH_TOKEN=.*$',
            f'REFRESH_TOKEN={new_refresh_token}',
            content,
            flags=re.MULTILINE
        )
        REFRESH_TOKEN = new_refresh_token

    env_path.write_text(content, encoding='utf-8')
    print("✅ Token 已更新到 .env 檔案")


def escape_drive_query(s: str) -> str:
    """Escape single quotes for Google Drive API q parameter."""
    return s.replace("\\", "\\\\").replace("'", "\\'")
