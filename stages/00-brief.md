STATUS: DONE

需求说明：团队成员会话模型走入死路（并发堵塞 / 钉死模型失败 / 自动模型全失败）时回退到团队会话正在选用的模型。
完整需求见 `docs/briefs/MRouteAgent-team-model-fallback-brief.md`。
本阶段由助手补全需求并分派；老板指定第一棒为架构师（设计、登记 ADR 建议 0128、拆规格开发），完成后重启部署验证并回报。

注：另一个「已发出消息撤回后从消息列表消失」的需求见 `docs/briefs/MRouteAgent-brief.md`，尚未处理；两条需求各自独立。
