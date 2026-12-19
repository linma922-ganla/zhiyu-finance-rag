import { $, el, button, icon } from "./ui.js";

const repo = "https://github.com/linma922-ganla/zhiyu-finance-rag";

function link(text, url) {
  const a = el("a", "guide-link", text, icon("external"));
  a.href = url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  return a;
}

export function tokenSteps() {
  return el("div", "token-steps",
    el("strong", "", "第一次接入金十？"),
    el("ol", "",
      el("li", "", "打开", link("金十官方平台", "https://mcp.jin10.com/app"),
        "，选择「立即体验」并登录。"),
      el("li", "", "进入「管理TOKEN」，首次使用先激活，再复制 MCP Token。"),
      el("li", "", "回到本机页面，粘贴到下方密码框，点击「验证并保存」。")),
    el("p", "", "验证和同步会调用你的金十账号，请先确认额度和计费。",
      link("查看官方图解", "https://mcp.jin10.com/app/doc.html")));
}

export function gettingStarted(synthetic, overview) {
  const managed = !synthetic && !$("#sync-settings").hidden;
  const section = el("section", "start-guide",
    el("h3", "", synthetic ? "从演示切换到本机新闻" : "第一次使用金十同步"));
  if (managed) {
    section.append(el("p", "", "在「数据概览」打开「配置 Token」，按指引申请并验证个人凭据。已有配置可直接选「今天」试同步。"),
      button("打开数据概览", "sync-action", () => {
        $("#dialog").close();
        overview();
      }, "database"));
  } else {
    section.append(el("p", "", synthetic ? "演示使用合成数据，点示例问题即可体验，无需 Token。" :
      "本页未开放同步设置。请检查本机服务是否已启动并启用同步。"),
      el("p", "", "需要真实新闻时，请在自己的 Windows 电脑安装 Web 依赖，停止占用同一端口的演示服务，再从项目目录运行 ",
        el("code", "", "scripts\\start_web.bat"), "，打开「数据概览」。请勿在公共演示页输入凭据。"),
      link("查看本机启动说明", repo + "/blob/feat/web-sync-dashboard/docs/web.md"));
  }
  section.append(el("p", "", "同步后点有记录的日期再提问。上游可能提前返回末页，近 7 天不保证都有数据。"),
    link("反馈试用或同步问题", repo + "/issues/8"),
    el("p", "muted", "只需提供版本、步骤、日期和脱敏报错。请勿附上 Token、原始日志或新闻正文。"));
  return section;
}
