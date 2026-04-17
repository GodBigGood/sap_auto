# -*- coding: utf-8 -*-
"""
SAP Operations Automation
Start with: uvicorn app:app --host 0.0.0.0 --port 8010
"""
from bootstrap import verify_runtime_dependencies

verify_runtime_dependencies("core", auto_install=True)

from fastapi import FastAPI, Query
from fastapi.responses import HTMLResponse, PlainTextResponse

from blacklist import BlacklistMiddleware, clear_blacklist
from config import APP_PASSWORD, APP_TITLE, HOST, PORT
from customer import router as customer_router
from logger import get_log_file_path, log, read_recent_logs
from process_center import router as process_router


def _is_authorized(pwd: str) -> bool:
    return pwd == APP_PASSWORD


def _render_home(pwd: str) -> str:
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{APP_TITLE}</title>
  <style>
    body {{
      margin: 0;
      background: linear-gradient(180deg, #f7f3ec 0%, #f1ebe1 100%);
      color: #171411;
      font: 16px/1.6 "Segoe UI", "Microsoft YaHei", sans-serif;
    }}
    .page {{ max-width: 980px; margin: 0 auto; padding: 40px 20px; }}
    .hero {{
      background: #fffdf8;
      border: 1px solid #ddd1c3;
      border-radius: 28px;
      padding: 32px;
      box-shadow: 0 24px 50px rgba(48, 36, 22, 0.08);
    }}
    h1 {{ margin: 0 0 8px; font-size: 36px; }}
    p {{ margin: 10px 0; color: #5d5449; }}
    .cards {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
      gap: 16px;
      margin-top: 24px;
    }}
    .card {{
      display: block;
      text-decoration: none;
      color: inherit;
      background: #f9f3ea;
      border: 1px solid #e4d8c9;
      border-radius: 20px;
      padding: 20px;
    }}
    .card strong {{ display: block; font-size: 20px; margin-bottom: 8px; }}
    .notes {{
      display: grid;
      gap: 12px;
      margin-top: 24px;
    }}
    .note {{
      background: #f8f2e8;
      border: 1px solid #e4d8c9;
      border-radius: 18px;
      padding: 16px 18px;
    }}
    .note strong {{ display: block; margin-bottom: 6px; font-size: 17px; }}
    .muted {{ color: #6b6157; }}
    code {{ background: #efe4d5; padding: 2px 6px; border-radius: 6px; }}
  </style>
</head>
<body>
  <div class="page">
    <div class="hero">
      <h1>{APP_TITLE}</h1>
      <p>SAP 侧协作控制台，用于 SAP 抓取、展示、重启、撤销，以及通用 Service Layer HTTP 代理。 / SAP-side collaboration console for SAP capture, display, restart, revoke, and generic Service Layer HTTP proxying.</p>
      <p>该服务同时也是 <code>bpm_auto</code> 调用 SAP 的远程边界。 / This service is also the remote SAP boundary used by <code>bpm_auto</code>.</p>
      <p class="muted">可用模块 / Available Modules</p>
      <div class="cards">
        <a class="card" href="/customer?pwd={pwd}">
          <strong>客户新增 / Customer Creation</strong>
          <div class="muted">通过 SAP Service Layer 创建并校验客户主数据。 / Create and validate customer master data through SAP Service Layer.</div>
        </a>
        <a class="card" href="/process?pwd={pwd}">
          <strong>流程中心 / Process Explorer</strong>
          <div class="muted">查询 SAP 侧单据流程，并查看供 BPM 远程协作使用的追溯结果。 / Search SAP-side document flows and inspect trace bundles for remote BPM collaboration.</div>
        </a>
        <a class="card" href="/sap_list?pwd={pwd}">
          <strong>SAP 未完结清单 / SAP Open List</strong>
          <div class="muted">查看当前 SAP 未完结流程，并跳转到详情或重置规划。 / Display current open SAP-side flows and jump into detail or reset planning.</div>
        </a>
        <a class="card" href="/sap/command?pwd={pwd}">
          <strong>SAP 命令网关 / SAP Command Gateway</strong>
          <div class="muted">暴露给 <code>bpm_auto</code> 和其他受控调用方使用的 SAP Service Layer 代理。 / Expose the SAP Service Layer proxy used by <code>bpm_auto</code> and other controlled callers.</div>
        </a>
        <a class="card" href="/log?pwd={pwd}">
          <strong>运行日志 / Runtime Log</strong>
          <div class="muted">查看运行日志、重置错误和网关调用记录。 / Inspect runtime logs, reset errors, and gateway activity.</div>
        </a>
      </div>
      <div class="notes">
        <div class="note">
          <strong>Collaboration Split / 协作分工</strong>
          <div class="muted"><code>sap_auto</code> 负责 SAP 抓取、展示、重启、撤销和通用 SAP HTTP 网关；<code>bpm_auto</code> 负责 BPM 运行态抓取、展示、重启和撤销。 / <code>sap_auto</code> owns SAP capture, display, restart, revoke, and the generic SAP HTTP gateway. <code>bpm_auto</code> owns BPM runtime capture, display, restart, and revoke.</div>
        </div>
        <div class="note">
          <strong>Stable Remote APIs / 稳定协作接口</strong>
          <div class="muted">除非两个服务一起升级，否则请保持 <code>/process/search</code>、<code>/process/detail</code>、<code>/sap_list/data</code>、<code>/process/reset-plan</code>、<code>/process/reset-execute</code> 和 <code>/sap/command*</code> 稳定。 / Keep <code>/process/search</code>, <code>/process/detail</code>, <code>/sap_list/data</code>, <code>/process/reset-plan</code>, <code>/process/reset-execute</code>, and <code>/sap/command*</code> stable unless both services are updated together.</div>
        </div>
        <div class="note">
          <strong>Blacklist Rule / 黑名单规则</strong>
          <div class="muted">当前只放行已注册路由；访问未配置 URL 会触发临时封锁。 / Only registered routes are reachable now; visiting an unknown URL triggers a temporary block.</div>
        </div>
        <div class="note">
          <strong>Project Notes / 项目说明</strong>
          <div class="muted">项目说明维护在 <code>sap_auto.md</code> 中；任何稳定 API、安全规则或协作边界调整，都应同步更新该文件。 / Project summary is maintained in <code>sap_auto.md</code>. Update that file together with any stable API, security rule, or cooperation-boundary change.</div>
        </div>
      </div>
      <p class="muted" style="margin-top:20px;">访问方式 / Access Pattern: <code>/?pwd=******</code></p>
    </div>
  </div>
</body>
</html>"""


def _render_unauthorized() -> str:
    return """<!doctype html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Unauthorized</title></head>
<body style="margin:0;background:#f5f1ea;color:#171411;font:16px/1.6 'Segoe UI','Microsoft YaHei',sans-serif;">
  <div style="max-width:760px;margin:72px auto;padding:24px;">
    <div style="background:#fffdf9;border:1px solid #d9cfc4;border-radius:20px;padding:28px;box-shadow:0 18px 40px rgba(45,33,20,.08);">
      <h1 style="margin:0 0 10px;">未授权访问 / Unauthorized</h1>
      <p>请通过带有 URL 密码的地址访问，例如：<code>/?pwd=******</code></p>
      <p>Please open the page with the URL password, for example: <code>/?pwd=******</code></p>
    </div>
  </div>
</body>
</html>"""


app = FastAPI(title=APP_TITLE)
app.add_middleware(BlacklistMiddleware)
app.include_router(customer_router)
app.include_router(process_router)


@app.on_event("startup")
async def startup_release_blacklist():
    released = clear_blacklist()
    log(f"[BLACKLIST] Startup release completed. Cleared {released} blocked IP(s).")


@app.get("/", response_class=HTMLResponse)
async def home(pwd: str = Query("", include_in_schema=False)):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized(), status_code=401)
    return HTMLResponse(_render_home(pwd))


@app.get("/log")
async def view_logs(pwd: str = Query("", include_in_schema=False)):
    if not _is_authorized(pwd):
        return HTMLResponse(_render_unauthorized(), status_code=401)
    content = read_recent_logs()
    return PlainTextResponse(content, media_type="text/plain; charset=utf-8")


log(f"[INFO] {APP_TITLE} configured at http://{HOST}:{PORT}")
log(f"[INFO] Log file: {get_log_file_path()}")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host=HOST, port=PORT, reload=False)
