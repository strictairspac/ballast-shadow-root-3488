import { request } from "./http.js";

export const api = {
  config: () => request("/workbench"),
  login: data => request("/auth/login", {method: "POST", data}),
  cases: () => request("/cases"),
  createCase: data => request("/cases", {method: "POST", data}),
  runs: () => request("/runs"),
  run: (id, signal) => request(`/runs/${id}`, {signal}),
  enqueue: (id, data) => request(`/cases/${id}/runs`, {method: "POST", data}),
  review: id => request(`/runs/${id}/review`),
  submitReview: (id, data) => request(`/runs/${id}/review`, {method: "POST", data}),
  export: id => request(`/runs/${id}/export`, {raw: true}),
  audit: () => request("/audit", {signal: AbortSignal.timeout(5000)}),
  recipeRoot: (params = "") => request(`/recipe-root${params}`),
  startRecipeQuery: data => request("/recipe-queries", {method: "POST", data}),
  recipeQueries: (active = true) => request(`/recipe-queries?active=${active ? "true" : "false"}`),
  recipeQuery: id => request(`/recipe-queries/${encodeURIComponent(id)}`),
  nextRecipeQuery: (id, cursor) => request(`/recipe-queries/${encodeURIComponent(id)}/next`, {
    method: "POST", data: cursor ? {cursor} : {},
  }),
  replayRecipeRoot: data => request("/recipe-root/events", {method: "POST", data}),
};
