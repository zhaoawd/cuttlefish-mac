"""向配置的 HTTP 接收端发送 systemd 节点检查失败事件。"""
import http.client
import ipaddress
import json
import os
import sys
import time
from urllib.parse import urlsplit


def is_loopback_host(host):
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def deliver(endpoint, event, retry_delay=1):
    url = urlsplit(endpoint)
    host = url.hostname
    if not host or url.username is not None or url.password is not None or url.fragment:
        raise ValueError("告警 URL 格式无效")
    if url.scheme == "https":
        connect = http.client.HTTPSConnection
    elif url.scheme == "http" and is_loopback_host(host):
        connect = http.client.HTTPConnection
    else:
        raise ValueError("告警接收端需要 HTTPS，回环测试地址可使用 HTTP")
    path = (url.path or "/") + ("?" + url.query if url.query else "")
    payload = json.dumps(event).encode()
    for attempt in range(3):
        connection = connect(host, url.port, timeout=4)
        try:
            connection.request("POST", path, payload, {"Content-Type": "application/json"})
            status = connection.getresponse().status
            if 200 <= status < 300:
                return
            if status != 429 and not 500 <= status < 600:
                raise ValueError(f"告警接收端返回 HTTP {status}")
            error = f"HTTP {status}"
        except (OSError, http.client.HTTPException) as exc:
            error = type(exc).__name__
        finally:
            connection.close()
        if attempt < 2:
            time.sleep(retry_delay * (attempt + 1))
    raise RuntimeError(f"节点告警投递三次失败，最后结果为 {error}")


def main():
    event = {"unit": sys.argv[1], "result": os.environ["MONITOR_SERVICE_RESULT"],
             "exit_code": os.environ.get("MONITOR_EXIT_CODE"), "status": os.environ.get("MONITOR_EXIT_STATUS"),
             "invocation": os.environ["MONITOR_INVOCATION_ID"]}
    deliver(os.environ["CF_ALERT_URL"], event)


if __name__ == "__main__":
    main()
