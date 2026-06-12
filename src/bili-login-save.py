import asyncio
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "bilibili-api"))

from bilibili_api import login_v2  # noqa: E402


OUT_PATH = Path("credentials")
QR_PATH = Path("credentials") / "bilibili_login_qrcode.png"


def get_next_credential_path():
    """获取下一个可用的凭据文件路径"""
    OUT_PATH.mkdir(parents=True, exist_ok=True)
    existing = sorted(OUT_PATH.glob("bilibili_credential*.json"))

    if not existing:
        return OUT_PATH / "bilibili_credential.json"

    # 提取序号
    numbers = []
    for f in existing:
        name = f.stem  # bilibili_credential 或 bilibili_credential_2
        if name == "bilibili_credential":
            numbers.append(1)
        elif "_" in name:
            try:
                numbers.append(int(name.split("_")[-1]))
            except ValueError:
                pass

    next_num = max(numbers) + 1 if numbers else 1
    if next_num == 1:
        return OUT_PATH / "bilibili_credential.json"
    return OUT_PATH / f"bilibili_credential_{next_num}.json"


def credential_payload(credential):
    cookies = credential.get_cookies()
    return {
        "sessdata": credential.sessdata,
        "bili_jct": credential.bili_jct,
        "buvid3": credential.buvid3,
        "buvid4": credential.buvid4,
        "dedeuserid": credential.dedeuserid,
        "ac_time_value": credential.ac_time_value,
        "cookies": cookies,
        "saved_at": int(time.time()),
    }


async def main():
    out_path = get_next_credential_path()
    QR_PATH.parent.mkdir(parents=True, exist_ok=True)

    qr = login_v2.QrCodeLogin(platform=login_v2.QrCodeLoginChannel.WEB)
    await qr.generate_qrcode()
    qr.get_qrcode_picture().to_file(str(QR_PATH))

    print(f"二维码图片已保存: {QR_PATH.resolve()}", flush=True)
    print("也可以直接扫描下面的终端二维码：", flush=True)
    print(qr.get_qrcode_terminal(), flush=True)
    print("请使用哔哩哔哩 App 扫码并确认登录。等待中...", flush=True)

    last_state = None
    while not qr.has_done():
        state = await qr.check_state()
        if state != last_state:
            print(f"登录状态: {state.value}", flush=True)
            last_state = state
        if state == login_v2.QrCodeLoginEvents.TIMEOUT:
            raise SystemExit("二维码已过期，请重新运行脚本。")
        await asyncio.sleep(1)

    credential = qr.get_credential()
    out_path.write_text(
        json.dumps(credential_payload(credential), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"登录成功，凭据已保存: {out_path.resolve()}", flush=True)
    print(
        "已保存字段: SESSDATA, bili_jct, DedeUserID, ac_time_value。"
        " 不在终端打印具体 token。",
        flush=True,
    )


if __name__ == "__main__":
    asyncio.run(main())
