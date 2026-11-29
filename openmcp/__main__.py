"""Tek giriş noktası: `python -m openmcp <komut>`.

Sunucular:   serve (API + MCP/HTTP + web, tek port) · mcp (stdio)
Araçlar:     image · chat · search · research · speak · listen · agent · usage · models · accounts
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

from openmcp.config import DEFAULT_CHAT_MODEL
from openmcp.errors import OpenMCPError


def _print_json(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=1))


def _container(**kwargs):
    from openmcp.container import Container
    return Container(**kwargs)


# ---------------------------------------------------------------------- komutlar

def cmd_mcp(args) -> None:
    from openmcp.mcp.server import main
    main()


def cmd_serve(args) -> None:
    from openmcp.server import main
    main(args.host, args.port)


def cmd_image(args) -> None:
    c = _container(allow_local_paths=True)
    prompt = Path(args.prompt_file).read_text(encoding="utf-8") if args.prompt_file else args.prompt
    spec = c.images.build_spec({
        "prompt": prompt, "size": args.size, "quality": args.quality, "n": args.n,
        "format": "gif" if args.gif else args.format, "background": args.background,
        "frames": args.frames, "frame_delay": args.frame_delay, "account": args.account,
        "references": [str(Path(p).resolve()) for p in args.image],
    })
    result = c.images.produce(spec)
    for item in result["files"]:
        source = c.gallery.path(item["name"])
        target = source
        if args.out:
            target = Path(args.out)
            if len(result["files"]) > 1:
                target = target.with_name(f"{target.stem}_{result['files'].index(item) + 1}{target.suffix}")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        print(f"kaydedildi {target} ({item['bytes']} bayt, {result['seconds']} sn)")


def cmd_chat(args) -> None:
    result = _container().chat.chat(args.prompt, system=args.system, model=args.model,
                                    effort=args.effort, transport=args.transport,
                                    on_delta=lambda t: print(t, end="", flush=True))
    print()
    if args.verbose:
        _print_json({k: result[k] for k in ("usage", "transport", "model")})


def cmd_conversation(args) -> None:
    result = _container().webview_chat.ask(
        args.prompt, model=args.model, system=args.system, language=args.language)
    print(result.get("text") or json.dumps(result, ensure_ascii=False, indent=1))
    if result.get("status") != 200:
        raise SystemExit(f"HTTP {result.get('status')}")


def cmd_probe(args) -> None:
    c = _container()
    from openmcp.codex.probe import Variant, summarize
    names = [n.strip() for n in args.drop.split(",") if n.strip()] if args.drop else []
    results = c.probe.ablate_headers(names) if names else \
        [c.probe.run(Variant("baseline"))]
    for r in results:
        print(r.to_dict())
    print("özet:", summarize(c.settings.data_dir / "probe_results.jsonl"))


def cmd_research(args) -> None:
    result = _container().chat.research(args.query, depth=args.depth, model=args.model,
                                        on_delta=None if args.json else
                                        (lambda t: print(t, end="", flush=True)))
    if args.json:
        _print_json({k: result.get(k) for k in ("text", "results", "sources", "source_count", "usage")})
    else:
        print(f"\n\n--- {result['source_count']} kaynak ---")


def cmd_search(args) -> None:
    result = _container().chat.search(args.query, max_results=args.max_results)
    if args.json:
        return _print_json(result)
    print(result["answer"] or "")
    for item in result["results"]:
        print(f"[{item['position']}] {item['title']} — {item['url']}")


def cmd_speak(args) -> None:
    from openmcp.audio import codec
    out = Path(args.out)
    result = _container().audio.speak(args.text, voice=args.voice)
    audio, _ = codec.encode(result["pcm"], out.suffix.lstrip(".") or "wav")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(audio)
    print(f"{out} · {result['seconds']} sn\n{result['transcript']}")


def cmd_listen(args) -> None:
    from openmcp.audio import codec
    path = Path(args.audio)
    pcm, rate = codec.to_pcm(path.read_bytes(), path.name)
    print(_container().audio.listen(pcm, rate=rate, language=args.language)["text"])


def cmd_agent(args) -> None:
    result = _container().agent.run(args.prompt, cwd=args.cwd, model=args.model,
                                    sandbox=args.sandbox, session=args.session)
    print(result["text"])
    print(f"\n[oturum {result['thread_id']} · {result['seconds']} sn]", file=sys.stderr)


def cmd_usage(args) -> None:
    usage = _container().usage.usage()
    if args.json:
        return _print_json(usage)
    primary, secondary = usage.get("primary") or {}, usage.get("secondary") or {}
    print(f"plan      : {usage.get('plan')}  ({usage.get('email')})")
    print(f"5 saatlik : %{primary.get('left_percent')} kaldı")
    print(f"haftalık  : %{secondary.get('left_percent')} kaldı")
    print(f"kredi     : {usage['credits'].get('balance')}")
    print(f"limit     : {'DOLDU' if usage.get('limit_reached') else 'açık'}")


def cmd_models(args) -> None:
    print("\n".join(_container().models.models(force=True)))


def cmd_accounts(args) -> None:
    from openmcp.auth import parse_auth_json
    c = _container()
    if args.action == "login":
        info = c.login.start()
        print("Tarayıcıda aç:", info["url"], flush=True)
        while (state := c.login.status(info["state"]))["status"] not in ("done", "error"):
            time.sleep(1)
        print(state)
    elif args.action == "refresh":
        print(c.auth.refresh(args.id, force=True))
    elif args.action == "use":
        c.auth.store.set_active(args.id)
        print(f"etkin hesap: {args.id}")
    elif args.action == "import":
        account_id = c.auth.store.add(parse_auth_json(Path(args.id).read_text(encoding="utf-8")))
        print(f"eklendi: {account_id}")
    else:
        for acc in c.auth.public_accounts():
            left = acc["expires_in"]
            print(f"{'*' if acc['active'] else ' '} {acc['id']:<10} {acc['label'][:32]:<32} "
                  f"{acc['plan']:<8} {f'{left // 3600} saat' if left else 'bitmiş'}")


# ---------------------------------------------------------------------- ayrıştırıcı

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="openmcp", description="ChatGPT/Codex yetenekleri: MCP, web, proxy, CLI")
    sub = p.add_subparsers(dest="command", required=True)

    def server(name, help_text, port, fn):
        s = sub.add_parser(name, help=help_text)
        s.add_argument("--host", default="127.0.0.1")
        s.add_argument("--port", type=int, default=port)
        s.set_defaults(fn=fn)

    sub.add_parser("mcp", help="MCP sunucusu (stdio)").set_defaults(fn=cmd_mcp)
    server("serve", "birleşik sunucu: API + MCP (HTTP) + web arayüzü", 8788, cmd_serve)
    server("proxy", "eski ad: serve", 8788, cmd_serve)
    server("web", "eski ad: serve", 8788, cmd_serve)

    s = sub.add_parser("image", help="görsel / GIF üret")
    s.add_argument("prompt", nargs="?")
    s.add_argument("--prompt-file")
    s.add_argument("-o", "--out", help="hedef dosya (verilmezse yalnızca galeriye kaydedilir)")
    s.add_argument("-i", "--image", action="append", default=[], help="referans görsel (tekrarlanabilir)")
    s.add_argument("--size", default="auto")
    s.add_argument("--quality", default="auto", choices=["low", "medium", "high", "auto"])
    s.add_argument("--format", default="png", choices=["png", "jpeg", "webp"])
    s.add_argument("--background", default="opaque", choices=["opaque", "transparent", "auto"])
    s.add_argument("--n", type=int, default=1)
    s.add_argument("--gif", action="store_true", help="animasyonlu GIF")
    s.add_argument("--frames", type=int, default=9)
    s.add_argument("--frame-delay", type=int, default=120)
    s.add_argument("--account")
    s.set_defaults(fn=cmd_image)

    s = sub.add_parser("chat", help="tek tur sohbet")
    s.add_argument("prompt")
    s.add_argument("-s", "--system")
    s.add_argument("-m", "--model", default=DEFAULT_CHAT_MODEL)
    s.add_argument("-e", "--effort")
    s.add_argument("--transport", default="auto", choices=["auto", "ws", "sse"])
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=cmd_chat)

    s = sub.add_parser("conversation", help="klasik webview sohbet (sentinel'li)")
    s.add_argument("prompt")
    s.add_argument("-m", "--model", default="auto")
    s.add_argument("-s", "--system")
    s.add_argument("--language", default="tr-TR")
    s.set_defaults(fn=cmd_conversation)

    s = sub.add_parser("probe", help="sistematik başlık/zamanlama deneyi")
    s.add_argument("--drop", help="virgülle ayrılmış çıkarılacak başlık adları")
    s.set_defaults(fn=cmd_probe)

    s = sub.add_parser("research", help="web araştırması")
    s.add_argument("query")
    s.add_argument("--depth", default="deep", choices=["quick", "deep"])
    s.add_argument("-m", "--model", default=DEFAULT_CHAT_MODEL)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_research)

    s = sub.add_parser("search", help="hızlı web araması (kaynak listesi)")
    s.add_argument("query")
    s.add_argument("-n", "--max-results", type=int, default=5)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_search)

    from openmcp.audio.realtime import DEFAULT_VOICE, VOICES
    s = sub.add_parser("speak", help="metni sese çevir (uzantı biçimi seçer: wav/mp3/opus…)")
    s.add_argument("text")
    s.add_argument("-o", "--out", required=True)
    s.add_argument("-v", "--voice", default=DEFAULT_VOICE, choices=VOICES)
    s.set_defaults(fn=cmd_speak)

    s = sub.add_parser("listen", help="ses dosyasını yazıya çevir")
    s.add_argument("audio")
    s.add_argument("--language")
    s.set_defaults(fn=cmd_listen)

    s = sub.add_parser("agent", help="codex exec ile ajan çalıştır")
    s.add_argument("prompt")
    s.add_argument("-C", "--cwd")
    s.add_argument("-m", "--model")
    s.add_argument("--sandbox", default="read-only")
    s.add_argument("--session")
    s.set_defaults(fn=cmd_agent)

    s = sub.add_parser("usage", help="plan ve kota")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_usage)

    sub.add_parser("models", help="model kataloğu").set_defaults(fn=cmd_models)

    s = sub.add_parser("accounts", help="hesaplar: list | login | refresh [id] | use <id> | import <auth.json>")
    s.add_argument("action", nargs="?", default="list",
                   choices=["list", "login", "refresh", "use", "import"])
    s.add_argument("id", nargs="?")
    s.set_defaults(fn=cmd_accounts)
    return p


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except AttributeError:
            pass
    args = build_parser().parse_args(argv)
    try:
        args.fn(args)
    except OpenMCPError as exc:
        print(f"hata: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
