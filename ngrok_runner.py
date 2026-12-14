import json
import os
import sys
import traceback

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ngrok_config.json")


def open_tunnel(ngrok, domain):
    """Try modern ngrok v3/v4 `url=` first, then `hostname=`, then `domain=`."""
    attempts = [
        {"url": f"https://{domain}"},
        {"hostname": domain},
        {"domain": domain},
    ]
    last_err = None
    for kwargs in attempts:
        try:
            return ngrok.connect(8000, **kwargs)
        except Exception as e:
            last_err = e
    raise last_err


def main():
    try:
        from pyngrok import ngrok, conf
    except ImportError:
        print("\n[ERROR] pyngrok is not installed. Run: python -m pip install pyngrok")
        input("\nPress Enter to close...")
        sys.exit(1)

    config = {}
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE, "r", encoding="utf-8") as f:
                config = json.load(f)
        except Exception:
            config = {}

    token = config.get("auth_token", "").strip()
    domain = config.get("domain", "").strip()

    if token and domain:
        print(f"Using saved ngrok domain: {domain}")
        change = input("Press Enter to continue (or type 'new' to change token/domain): ").strip().lower()
        if change == "new":
            token = ""
            domain = ""

    while not token:
        token = input("Paste your free ngrok Authtoken (from dashboard.ngrok.com): ").strip()

    while not domain:
        raw = input("Paste your free static domain (e.g. clerk-duke-overbid.ngrok-free.dev): ").strip()
        domain = raw.replace("https://", "").replace("http://", "").strip().strip("/")

    try:
        with open(CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"auth_token": token, "domain": domain}, f, indent=2)
    except Exception:
        pass

    print(f"\nConnecting tunnel to https://{domain} ...")
    try:
        conf.get_default().auth_token = token
        try:
            ngrok.set_auth_token(token)
        except Exception:
            pass
        tunnel = open_tunnel(ngrok, domain)
        print("\n=========================================================")
        print("  FIXED URL READY:", tunnel.public_url)
        print("=========================================================")
        print("Paste that URL into Apex AI -> Settings -> Advanced -> MT5 Bridge URL")
        print("Keep BOTH windows open while trading!")
    except Exception as e:
        print("\n[TUNNEL ERROR]", e)
        print("\nFull details:")
        traceback.print_exc()

    input("\nPress Enter to close this window...")


if __name__ == "__main__":
    main()
