import React, { useLayoutEffect, useState } from "react";
import { createPortal } from "react-dom";

// Presentation metadata only. Original controls, handlers and requests own all
// business state. Comment summaries mirror the authoritative rendered controls.
export function ChaoshuWorkspace({ context }) {
  const [host, setHost] = useState(null);
  const [summary, setSummary] = useState({ count: "等待加载" });
  useLayoutEffect(() => {
    document.body.dataset.csPage = context.tab;
    document.body.dataset.csPlatform = context.platform;
  }, [context.tab, context.platform]);
  useLayoutEffect(() => {
    if (context.tab !== "comments") return;
    const node = document.createElement("div");
    node.className = "cs-comment-summary";
    document.querySelector('[data-panel="comments"]').prepend(node);
    setHost(node);
    const count = document.getElementById("comment-filter-count");
    const update = () => setSummary({ count: count.textContent.trim() || "等待加载" });
    const observer = new MutationObserver(update);
    [count].forEach(el => observer.observe(el, { childList: true, subtree: true, characterData: true }));
    update();
    return () => { observer.disconnect(); node.remove(); };
  }, [context.tab]);
  if (context.tab !== "comments" || !host) return null;
  return createPortal(<div className="cs-summary-grid" aria-label="当前评论范围与选择">
    <div><span>评论记录</span><strong>{summary.count}</strong><small>当前筛选范围 · 本页 / 匹配总数</small></div>
    <div><span>评论查询与导出</span><p>按来源、分组和评论内容筛选；互动操作请使用内容与互动模块。</p></div>
  </div>, host);
}
