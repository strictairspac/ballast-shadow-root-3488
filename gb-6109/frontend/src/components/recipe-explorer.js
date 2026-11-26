import { api } from "../api/workbench.js";
import { errorText, field } from "./common/fields.js";
import { empty, section } from "./common/panel.js";
import { el } from "../utils/dom.js";

const LAST_QUERY_KEY = "recipe-query:last-id";

function saveLastQueryId(queryId) {
  try {
    window.localStorage.setItem(LAST_QUERY_KEY, queryId);
  } catch {
    // Storage may be unavailable; the durable server-side list still works.
  }
}

function readLastQueryId() {
  try {
    return window.localStorage.getItem(LAST_QUERY_KEY) || "";
  } catch {
    return "";
  }
}

function sourceBadge(root) {
  return el("strong", {"data-testid": "recipe-source-root", class: "root-badge"}, root);
}

function recipeTable(items) {
  return el("div", {class: "table-scroll", tabindex: "0", "aria-label": "配方查询结果"},
    el("table", {"data-testid": "recipe-table"},
      el("thead", {}, el("tr", {},
        el("th", {scope: "col"}, "配方号"),
        el("th", {scope: "col"}, "细料基点"),
        el("th", {scope: "col"}, "粗料基点"),
        el("th", {scope: "col"}, "来源根"))),
      el("tbody", {}, items.map(item => el("tr", {"data-testid": "recipe-row"},
        el("td", {}, item.recipe || item.code),
        el("td", {}, String(item.fine_bp)),
        el("td", {}, String(item.coarse_bp)),
        el("td", {}, sourceBadge(item.source_root || item.root || `R${item.root_number}`)))))));
}

export async function recipeExplorer(user, caseId = null) {
  let currentPage = null;
  let loadedItems = [];

  const rootHost = el("div", {"data-testid": "recipe-root-summary", class: "root-summary"});
  const activeHost = el("div", {"data-testid": "active-recipe-queries", class: "active-queries"});
  const resultHost = el("div", {"data-testid": "recipe-query-result"}, empty("设置细料区间后开始查询；查询快照不会占用物理页池。"));
  const replayHost = el("div", {"data-testid": "recipe-replay-panel"});

  function scopeParams() {
    return caseId ? `?case_id=${encodeURIComponent(caseId)}` : "";
  }

  function scopeBody() {
    return caseId ? {case_id: caseId} : {};
  }

  async function refreshRoot() {
    try {
      const root = await api.recipeRoot(scopeParams());
      rootHost.replaceChildren(
        el("span", {class: "root-badge", "data-testid": "current-root"}, `当前生效根 ${root.root}`),
        el("span", {}, `物理页 ${root.physical_pages_used}/${root.budget}，空闲 ${root.free_pages}`),
        el("span", {}, "区间查询使用独立快照，不占页池、不阻塞签发"),
      );
    } catch (error) {
      rootHost.replaceChildren(el("p", {role: "alert"}, `配方根暂不可用：${error.message}`));
    }
  }

  async function resumeQuery(queryId) {
    const id = String(queryId || "").trim();
    if (!id) throw new Error("请输入查询号");
    currentPage = await api.nextRecipeQuery(id);
    loadedItems = [...currentPage.items];
    saveLastQueryId(currentPage.query_id);
    renderResult();
    await refreshActive();
  }

  async function refreshActive() {
    try {
      const queries = await api.recipeQueries(true);
      if (!queries.length) {
        activeHost.replaceChildren();
        return;
      }
      activeHost.replaceChildren(
        el("h3", {}, "可恢复的未读完查询"),
        el("div", {class: "query-chips"}, queries.map(item => el("button", {
          type: "button",
          class: "query-chip",
          "data-testid": "resume-query",
          title: item.query_id,
          "aria-label": `续读未完成查询 ${item.query_id}，来源 ${item.root}`,
          onclick: () => resumeQuery(item.query_id).catch(error => {
            activeHost.dataset.error = error.message;
          }),
        }, `续读 ${item.query_id.slice(0, 8)}… · ${item.root} · 第${item.page_number}页`))),
      );
    } catch {
      // The recovery list is optional; direct query-id resume remains available.
      activeHost.replaceChildren();
    }
  }

  function renderResult() {
    if (!currentPage) return;
    const page = currentPage;
    const nextButton = page.has_more ? el("button", {
      type: "button",
      "data-testid": "next-recipe-page",
      onclick: async event => {
        event.currentTarget.disabled = true;
        try {
          currentPage = await api.nextRecipeQuery(page.query_id, page.next_cursor);
          loadedItems.push(...currentPage.items);
          saveLastQueryId(currentPage.query_id);
          renderResult();
          await refreshActive();
        } catch (error) {
          const alert = resultHost.querySelector("[role=alert]");
          if (alert) alert.textContent = error.message;
          event.currentTarget.disabled = false;
        }
      },
    }, "下一页（沿用首查根）") : null;

    resultHost.replaceChildren(
      el("div", {class: "query-meta", "data-testid": "recipe-page-meta"},
        el("span", {"data-testid": "query-id"}, `查询号：${page.query_id}`),
        el("span", {"data-testid": "page-number"}, `第 ${page.page_number} 页`),
        el("span", {class: "root-badge", "data-testid": "page-source-root"}, `来源根 ${page.source_root || page.root}`),
        el("span", {}, `本页 ${page.items.length} 条 / 已载入 ${loadedItems.length} 条`),
      ),
      errorText(),
      loadedItems.length ? recipeTable(loadedItems) : empty("该区间在首查根中没有更多配方。"),
      el("div", {class: "query-actions"},
        nextButton,
        page.done ? el("span", {"data-testid": "query-done"}, "已读到末尾；同配比配方按配方号稳定排序，不重不漏。") : null),
    );
  }

  const minInput = el("input", {name: "fine_min", type: "number", min: "0", max: "10000", step: "1", value: "0", required: true});
  const maxInput = el("input", {name: "fine_max", type: "number", min: "0", max: "10000", step: "1", value: "10000", required: true});
  const sizeInput = el("input", {name: "page_size", type: "number", min: "1", max: "1000000", step: "1", value: "2", required: true});
  const form = el("form", {"data-testid": "recipe-query-form", class: "recipe-query-form"},
    field("细料下限（基点，含）", minInput),
    field("细料上限（基点，含）", maxInput),
    field("每页条数", sizeInput, "相同细料配比按配方号排序。"),
    el("button", {type: "submit", "data-testid": "start-recipe-query"}, "按细料区间查询"),
    errorText());

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const button = form.querySelector("button[type=submit]");
    const alert = form.querySelector("[role=alert]");
    alert.textContent = "";
    button.disabled = true;
    try {
      currentPage = await api.startRecipeQuery({
        ...scopeBody(),
        fine_min: Number(minInput.value),
        fine_max: Number(maxInput.value),
        page_size: Number(sizeInput.value),
      });
      loadedItems = [...currentPage.items];
      saveLastQueryId(currentPage.query_id);
      renderResult();
      await refreshActive();
    } catch (error) {
      alert.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  const resumeInput = el("input", {
    name: "query_id", "data-testid": "resume-query-id",
    placeholder: "粘贴未读完的查询号", autocomplete: "off",
  });
  const lastQueryId = readLastQueryId();
  const resumeForm = el("form", {class: "resume-form", "data-testid": "resume-query-form"},
    resumeInput,
    el("button", {type: "submit", "data-testid": "resume-query-button"}, "重启后恢复并续读"),
    lastQueryId ? el("button", {
      type: "button",
      "data-testid": "resume-last-query",
      title: lastQueryId,
      onclick: () => resumeQuery(lastQueryId).catch(error => {
        const alert = resumeForm.querySelector("[role=alert]");
        if (alert) alert.textContent = error.message;
      }),
    }, "继续上次查询") : null,
    errorText());
  resumeForm.addEventListener("submit", async event => {
    event.preventDefault();
    const alert = resumeForm.querySelector("[role=alert]");
    alert.textContent = "";
    try {
      await resumeQuery(resumeInput.value);
    } catch (error) {
      alert.textContent = error.message;
    }
  });

  if (user?.role === "operator") {
    const changes = el("textarea", {
      name: "changes", rows: "5", spellcheck: "false",
      "aria-label": "发布变更 JSON",
    }, JSON.stringify([
      {recipe: "BR-051", fine_bp: 2700, coarse_bp: 7300},
      {recipe: "BR-052", fine_bp: 3200, coarse_bp: 6800},
    ], null, 2));
    const phase = el("select", {name: "phase", "aria-label": "断电/发布阶段"},
      el("option", {value: "volatile"}, "刷盘前断电（volatile）"),
      el("option", {value: "flushed"}, "刷盘后换根前（flushed）"),
      el("option", {value: "published", selected: true}, "原子发布（published）"));
    const replayAlert = errorText();
    const resultPre = el("pre", {"data-testid": "replay-result", class: "replay-result"}, "");

    async function runEvent(body) {
      const result = await api.replayRecipeRoot({...scopeBody(), ...body});
      resultPre.textContent = JSON.stringify({
        step: result.step_number,
        root: result.root,
        label: result.label,
        assigned: result.assigned,
        recycled: result.recycled,
        released: result.released,
      }, null, 2);
      await refreshRoot();
    }

    const reviseButton = el("button", {type: "button", "data-testid": "replay-revise"}, "执行重演一步");
    reviseButton.addEventListener("click", async () => {
      replayAlert.textContent = "";
      reviseButton.disabled = true;
      try {
        let parsed;
        try {
          parsed = JSON.parse(changes.value);
        } catch {
          throw new Error("发布变更 JSON 无法解析");
        }
        await runEvent({op: "revise", phase: phase.value, changes: parsed});
      } catch (error) {
        replayAlert.textContent = error.message;
      } finally {
        reviseButton.disabled = false;
      }
    });
    const releaseButton = el("button", {type: "button", "data-testid": "replay-release"}, "释放基准根");
    releaseButton.addEventListener("click", async () => {
      replayAlert.textContent = "";
      releaseButton.disabled = true;
      try {
        await runEvent({op: "release_baseline"});
      } catch (error) {
        replayAlert.textContent = error.message;
      } finally {
        releaseButton.disabled = false;
      }
    });

    replayHost.replaceChildren(el("details", {"data-testid": "replay-details"},
      el("summary", {}, "发布重演 / 换根（可在翻页之间执行）"),
      field("阶段", phase),
      field("变更配方", changes),
      el("div", {class: "button-row"}, reviseButton, releaseButton),
      replayAlert,
      resultPre));
  }

  const node = section("可见配方根 · 细料区间查询",
    rootHost,
    form,
    resumeForm,
    activeHost,
    resultHost,
    replayHost);
  node.setAttribute("data-testid", "recipe-root-explorer");

  await refreshRoot();
  await refreshActive();
  return node;
}
