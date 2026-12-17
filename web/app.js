"use strict";

const state = { types: [], examples: [], status: null, aiStatus: null, toastTimer: null };
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

async function request(path, options = {}) {
  const response = await fetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(body.error || `Erreur HTTP ${response.status}`);
  return body;
}

function notify(message, error = false) {
  const toast = $("#toast");
  toast.textContent = message;
  toast.classList.toggle("toast-error", error);
  toast.classList.add("visible");
  clearTimeout(state.toastTimer);
  state.toastTimer = setTimeout(() => toast.classList.remove("visible"), 3600);
}

function showPanel(name) {
  $$(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.panel === name));
  $$(".panel").forEach((panel) => panel.classList.toggle("active", panel.id === `panel-${name}`));
}

function splitTerms(value) {
  return value.split(/[\n,]/).map((part) => part.trim()).filter(Boolean);
}

function addFieldRow(field = {}) {
  const template = document.createElement("div");
  template.className = "field-row";
  template.innerHTML = `
    <div class="field-row-main">
      <label><span>Nom du champ</span><input class="text-input" data-field-name maxlength="100" placeholder="Ex. : Numéro de facture" value="${escapeHtml(field.name || "")}" required></label>
      <label><span>Identifiant <i>auto si vide</i></span><input class="text-input" data-field-id maxlength="64" placeholder="numero_facture" value="${escapeHtml(field.id || "")}"></label>
      <label><span>Méthode</span><select class="text-input" data-field-strategy><option value="label">Libellé à proximité</option><option value="date">Date près d’un libellé</option><option value="regex">Expression régulière</option></select></label>
      <label class="field-aliases"><span>Libellés connus</span><input class="text-input" data-field-aliases placeholder="Ex. : N° facture, Invoice No." value="${escapeHtml((field.aliases || []).join(", "))}"></label>
      <button type="button" class="icon-button remove-field" aria-label="Supprimer ce champ" title="Supprimer ce champ">×</button>
    </div>
    <details class="field-advanced"><summary>Options du champ</summary>
      <label class="field-label">Expression régulière <span class="optional">(groupe nommé ?P&lt;value&gt;, premier groupe ou correspondance complète)</span><input class="text-input" data-field-pattern value="${escapeHtml(field.pattern || "")}" placeholder="Ex. : Facture\\s+n°\\s*(?P&lt;value&gt;[A-Z0-9-]+)"></label>
      <label class="field-label">Format de sortie<select class="text-input" data-field-normalizer><option value="trim">Texte brut nettoyé</option><option value="uppercase">MAJUSCULES</option><option value="digits">Chiffres uniquement</option><option value="date_iso">Date ISO (AAAA-MM-JJ)</option></select></label>
      <label class="check-label"><input type="checkbox" data-field-required ${field.required ? "checked" : ""}> Champ obligatoire</label>
    </details>`;
  $("[data-field-strategy]", template).value = field.strategy || "label";
  $("[data-field-normalizer]", template).value = field.normalizer || "trim";
  $(".remove-field", template).addEventListener("click", () => template.remove());
  $("#field-rows").append(template);
}

function buildTypePayload() {
  const name = $("#type-name").value.trim();
  const id = $("#type-id").value.trim();
  const fields = $$(".field-row", $("#field-rows")).map((row) => ({
    name: $(`[data-field-name]`, row).value.trim(),
    id: $(`[data-field-id]`, row).value.trim(),
    strategy: $(`[data-field-strategy]`, row).value,
    aliases: splitTerms($(`[data-field-aliases]`, row).value),
    pattern: $(`[data-field-pattern]`, row).value.trim(),
    normalizer: $(`[data-field-normalizer]`, row).value,
    required: $(`[data-field-required]`, row).checked,
  })).filter((field) => field.name);
  return {
    id,
    name,
    description: $("#type-description").value.trim(),
    keywords: splitTerms($("#type-keywords").value),
    exclude_keywords: splitTerms($("#type-excludes").value),
    threshold: Number($("#type-threshold").value),
    fields,
  };
}

function resetTypeForm() {
  $("#type-form").reset();
  $("#type-id").value = "";
  $("#field-rows").replaceChildren();
  $("#type-form-title").textContent = "Nouvelle fiche";
  $("#save-type").textContent = "Enregistrer la fiche";
  $("#cancel-edit").classList.add("hidden");
  $("#type-threshold").value = "0.22";
  $("#threshold-value").textContent = "0.22";
  $("#type-error").textContent = "";
}

function editType(type) {
  $("#type-id").value = type.id;
  $("#type-name").value = type.name;
  $("#type-description").value = type.description || "";
  $("#type-keywords").value = (type.keywords || []).join("\n");
  $("#type-excludes").value = (type.exclude_keywords || []).join("\n");
  $("#type-threshold").value = String(type.threshold ?? 0.28);
  $("#threshold-value").textContent = Number(type.threshold ?? 0.28).toFixed(2);
  $("#field-rows").replaceChildren();
  (type.fields || []).forEach(addFieldRow);
  $("#type-form-title").textContent = `Modifier : ${type.name}`;
  $("#save-type").textContent = "Enregistrer les modifications";
  $("#cancel-edit").classList.remove("hidden");
  $("#type-error").textContent = "";
  showPanel("types");
  window.scrollTo({ top: $("#type-form").getBoundingClientRect().top + window.scrollY - 24, behavior: "smooth" });
}

function renderTypes() {
  const list = $("#type-list");
  $("#type-count").textContent = state.types.length;
  if (!state.types.length) {
    list.innerHTML = `<div class="empty-state compact"><strong>Aucune fiche</strong><p>Créez un type pour commencer.</p></div>`;
    return;
  }
  list.innerHTML = state.types.map((type) => `
    <article class="type-item">
      <div class="type-item-top"><div><h4>${escapeHtml(type.name)}</h4><p>${escapeHtml(type.description || "Fiche de classification locale")}</p></div><span class="field-count">${(type.fields || []).length} champ${(type.fields || []).length > 1 ? "s" : ""}</span></div>
      <div class="type-keywords">${(type.keywords || []).slice(0, 5).map((word) => `<span>${escapeHtml(word)}</span>`).join("") || `<em>Pas de mots-clés configurés</em>`}</div>
      <div class="type-actions"><button class="text-button edit-type" data-id="${escapeHtml(type.id)}">Modifier la fiche</button><button class="text-button danger-text delete-type" data-id="${escapeHtml(type.id)}">Supprimer</button></div>
    </article>`).join("");
  $$(".edit-type", list).forEach((button) => button.addEventListener("click", () => {
    const type = state.types.find((item) => item.id === button.dataset.id);
    if (type) editType(type);
  }));
  $$(".delete-type", list).forEach((button) => button.addEventListener("click", async () => {
    const type = state.types.find((item) => item.id === button.dataset.id);
    if (!type || !confirm(`Supprimer « ${type.name} » et ses exemples d’apprentissage ?`)) return;
    try {
      await request(`/api/types/${encodeURIComponent(type.id)}`, { method: "DELETE" });
      await refreshAll();
      notify("Fiche supprimée.");
    } catch (error) { notify(error.message, true); }
  }));
}

function fieldInputMarkup(field, value = "", source = "") {
  const suggestion = source === "vision_ai" ? `<small class="small-hint">Suggestion de l’IA locale — à vérifier</small>` : "";
  return `<label class="result-field"><span>${escapeHtml(field.name)}${field.required ? ` <b class="required-mark">Requis</b>` : ""}</span>${suggestion}<input class="text-input result-field-input" data-field-id="${escapeHtml(field.id)}" value="${escapeHtml(value)}" placeholder="${field.required ? "À renseigner" : "Non détecté"}"></label>`;
}

function resultFieldsMarkup(result, categoryId) {
  const type = state.types.find((item) => item.id === categoryId);
  if (!type) return `<div class="no-fields">Sélectionnez une fiche pour afficher ses champs.</div>`;
  return (type.fields || []).map((field) => {
    const extracted = result.fields?.[field.id];
    return fieldInputMarkup(field, extracted?.value || "", extracted?.source || "");
  }).join("") || `<div class="no-fields">Cette fiche n’a pas encore de champ. Vous pouvez les ajouter dans « Types & extraction ».</div>`;
}

function renderResult(result) {
  const candidates = result.classification.candidates || [];
  const chosen = result.classification.category_id || "";
  const options = [
    `<option value="">À vérifier / type inconnu</option>`,
    ...state.types.map((type) => `<option value="${escapeHtml(type.id)}" ${type.id === chosen ? "selected" : ""}>${escapeHtml(type.name)}</option>`),
  ].join("");
  const candidateText = candidates.length ? candidates.map((item) => `${item.name} (${Math.round(item.confidence * 100)} %)`).join(" · ") : "Pas de correspondance convaincante";
  const card = document.createElement("article");
  card.className = "result-card";
  card.dataset.documentId = result.document_id;
  card.dataset.filename = result.filename;
  card.innerHTML = `
    <div class="result-header"><div class="result-file-icon">DOC</div><div class="result-file"><h3>${escapeHtml(result.filename)}</h3><p>${escapeHtml(result.method)} · <span>${result.text.length.toLocaleString("fr-FR")} caractères extraits</span></p>${result.vision_message ? `<small class="small-hint">IA locale indisponible pour ce fichier : ${escapeHtml(result.vision_message)}</small>` : ""}</div><div class="confidence-chip ${result.classification.category_id ? "confidence-good" : "confidence-review"}">${result.classification.category_id ? `${Math.round(result.classification.confidence * 100)} %` : "À vérifier"}</div></div>
    <div class="result-class"><label class="field-label">Type détecté — corrigez si besoin<select class="text-input result-category">${options}</select></label><div class="muted candidate-line">Pistes : ${escapeHtml(candidateText)}</div></div>
    <div class="result-fields-wrap"><div class="result-fields-heading"><h4>Informations extraites</h4><span class="muted">Vous pouvez corriger chaque valeur</span></div><div class="result-fields">${resultFieldsMarkup(result, chosen)}</div></div>
    <details class="ocr-details"><summary>Voir / corriger le texte OCR complet</summary><textarea class="text-input ocr-text" rows="9" spellcheck="false">${escapeHtml(result.text)}</textarea><span class="small-hint">Les corrections apportées au texte sont incluses si vous l’enregistrez comme exemple.</span></details>
    <div class="result-footer"><label class="check-label consent-check"><input type="checkbox" class="save-example-consent"> Je demande à conserver le texte OCR corrigé comme exemple local</label><button class="button button-primary button-small save-example" disabled>Enregistrer comme exemple</button></div>`;
  $(".result-category", card).addEventListener("change", (event) => {
    $(".result-fields", card).innerHTML = resultFieldsMarkup(result, event.target.value);
  });
  $(".save-example-consent", card).addEventListener("change", (event) => {
    $(".save-example", card).disabled = !event.target.checked;
  });
  $(".save-example", card).addEventListener("click", async (event) => {
    const categoryId = $(".result-category", card).value;
    if (!categoryId) return notify("Choisissez un type avant d’enregistrer l’exemple.", true);
    const fields = {};
    $$(".result-field-input", card).forEach((input) => { fields[input.dataset.fieldId] = input.value.trim(); });
    const button = event.currentTarget;
    button.disabled = true;
    try {
      await request("/api/examples", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ category_id: categoryId, text: $(".ocr-text", card).value, fields, source_name: result.filename }),
      });
      await refreshExamples();
      $(".save-example-consent", card).checked = false;
      button.textContent = "Exemple enregistré";
      notify("Exemple ajouté à l’apprentissage local.");
    } catch (error) {
      button.disabled = false;
      notify(error.message, true);
    }
  });
  return card;
}

async function processFile(file) {
  const body = new FormData();
  body.append("file", file, file.name);
  return request("/api/process", { method: "POST", body });
}

function currentResults() {
  return $$(".result-card", $("#results")).map((card) => {
    const categoryId = $(".result-category", card).value;
    const type = state.types.find((item) => item.id === categoryId);
    const fields = {};
    $$(".result-field-input", card).forEach((input) => {
      const config = type?.fields?.find((item) => item.id === input.dataset.fieldId);
      fields[config?.name || input.dataset.fieldId] = input.value.trim();
    });
    const confidenceText = $(".confidence-chip", card).textContent.trim();
    return {
      filename: card.dataset.filename,
      type: type?.name || "À vérifier",
      type_id: categoryId || null,
      confidence: confidenceText.includes("%") ? Number(confidenceText.replace("%", "")) / 100 : null,
      fields,
    };
  });
}

function downloadFile(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const link = document.createElement("a");
  link.href = URL.createObjectURL(blob);
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function exportCsv() {
  const results = currentResults();
  const fieldNames = [...new Set(results.flatMap((item) => Object.keys(item.fields)))];
  const columns = ["Fichier", "Type", "Confiance", ...fieldNames];
  const quote = (value) => `"${String(value ?? "").replace(/"/g, '""')}"`;
  const rows = [columns, ...results.map((item) => [item.filename, item.type, item.confidence ?? "", ...fieldNames.map((name) => item.fields[name] || "")])];
  downloadFile("resultats-ocr-local.csv", "\uFEFF" + rows.map((row) => row.map(quote).join(",")).join("\r\n"), "text/csv;charset=utf-8");
}

function exportJson() {
  downloadFile("resultats-ocr-local.json", JSON.stringify(currentResults(), null, 2), "application/json;charset=utf-8");
}

function renderExamples() {
  const list = $("#examples-list");
  const none = $("#no-examples");
  $("#example-count").textContent = state.examples.length;
  none.classList.toggle("hidden", state.examples.length > 0);
  $("#clear-examples").disabled = state.examples.length === 0;
  if (!state.examples.length) { list.replaceChildren(); return; }
  list.innerHTML = state.examples.map((item) => {
    const type = state.types.find((candidate) => candidate.id === item.category_id);
    return `<article class="example-item"><div class="example-symbol">✓</div><div class="example-content"><strong>${escapeHtml(item.source_name || "Document sans nom")}</strong><span>${escapeHtml(type?.name || "Type supprimé")} · ${escapeHtml(new Date(item.created_at).toLocaleString("fr-FR"))}</span></div><button class="text-button danger-text remove-example" data-id="${escapeHtml(item.id)}">Supprimer</button></article>`;
  }).join("");
  $$(".remove-example", list).forEach((button) => button.addEventListener("click", async () => {
    if (!confirm("Supprimer cet exemple local ?")) return;
    try { await request(`/api/examples/${encodeURIComponent(button.dataset.id)}`, { method: "DELETE" }); await refreshExamples(); notify("Exemple supprimé."); }
    catch (error) { notify(error.message, true); }
  }));
}

async function refreshExamples() {
  state.examples = await request("/api/examples");
  renderExamples();
}

async function refreshAll() {
  state.types = await request("/api/types");
  renderTypes();
  await refreshExamples();
}

async function initStatus() {
  try {
    state.status = await request("/api/status");
    const engine = state.status.ocr_engine || "Tesseract";
    $("#runtime-status").innerHTML = `<span class="status-dot"></span> Application en local <span class="status-separator">·</span> ${state.status.ocr_available ? `OCR prêt (${escapeHtml(engine)})` : "OCR indisponible"}`;
    $("#runtime-status").classList.toggle("status-warning", !state.status.ocr_available);
    $("#footer-ocr").textContent = state.status.ocr_available ? `Moteur OCR local : prêt (${engine})` : "Moteur OCR : indisponible — lecture texte toujours disponible";
    $("#data-location").textContent = `Dossier des données locales : ${state.status.data_dir}`;
    if (!state.status.ocr_available) $("#runtime-status").title = state.status.ocr_message;
    else if (state.status.vision_message) $("#runtime-status").title = state.status.vision_message;
  } catch (error) {
    $("#runtime-status").textContent = `Erreur de connexion à l’application locale : ${error.message}`;
    $("#runtime-status").classList.add("status-warning");
  }
}

function renderAiStatus(status) {
  state.aiStatus = status;
  const title = $("#ai-manager-title");
  const message = $("#ai-manager-message");
  const button = $("#ai-setup");
  const progressTrack = $("#ai-progress-track");
  const progressBar = $("#ai-progress-bar");
  const progress = Math.max(0, Math.min(100, Math.round((status.progress || 0) * 100)));

  title.textContent = status.busy ? "Préparation de l’IA locale…" : status.running ? "IA locale lancée" : status.installed ? "Modèle IA installé" : "IA vision locale (facultative)";
  message.textContent = status.error || status.stage || (status.installed
    ? "Le modèle est présent sur cet ordinateur. Vous pouvez le lancer à tout moment."
    : "Téléchargez les composants (environ 1,6 Go) puis lancez le modèle. Une connexion Internet est nécessaire uniquement pour cette étape.");
  message.classList.toggle("ai-error", Boolean(status.error));
  progressTrack.classList.toggle("hidden", !status.busy);
  progressBar.style.width = `${progress}%`;
  progressTrack.setAttribute("aria-valuenow", String(progress));
  button.disabled = Boolean(status.busy || status.running);
  button.textContent = status.busy ? `Préparation… ${progress}%` : status.running ? "IA lancée" : status.installed ? "Lancer le modèle IA" : "Télécharger et lancer l’IA";
}

async function refreshAiStatus() {
  try {
    const status = await request("/api/ai/status");
    renderAiStatus(status);
    return status;
  } catch (error) {
    $("#ai-manager-message").textContent = `État du modèle indisponible : ${error.message}`;
    $("#ai-manager-message").classList.add("ai-error");
    $("#ai-setup").disabled = true;
    return null;
  }
}

async function monitorAiSetup() {
  let status = state.aiStatus;
  while (status?.busy) {
    await new Promise((resolve) => setTimeout(resolve, 1200));
    status = await request("/api/ai/status");
    renderAiStatus(status);
  }
  if (status?.error) notify(status.error, true);
  else if (status?.running) notify("Le modèle IA local est lancé et prêt.");
}

async function setupAi() {
  const status = state.aiStatus;
  if (!status?.installed && !confirm("Le modèle IA et son moteur nécessitent environ 1,6 Go d’espace disque et une connexion Internet. Les fichiers seront téléchargés depuis leurs sources officielles et vérifiés par SHA-256. Continuer ?")) return;
  $("#ai-setup").disabled = true;
  try {
    const response = await request("/api/ai/setup", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    renderAiStatus(response);
    await monitorAiSetup();
  } catch (error) {
    await refreshAiStatus();
    notify(error.message, true);
  }
}

function setupEvents() {
  $$(".tab").forEach((tab) => tab.addEventListener("click", () => showPanel(tab.dataset.panel)));
  $("#choose-files").addEventListener("click", () => $("#file-input").click());
  const uploadBox = $(".upload-box");
  uploadBox.addEventListener("click", (event) => { if (!event.target.closest("button")) $("#file-input").click(); });
  uploadBox.addEventListener("dragover", (event) => { event.preventDefault(); uploadBox.classList.add("dragging"); });
  uploadBox.addEventListener("dragleave", () => uploadBox.classList.remove("dragging"));
  uploadBox.addEventListener("drop", async (event) => {
    event.preventDefault(); uploadBox.classList.remove("dragging"); await handleFiles([...event.dataTransfer.files]);
  });
  $("#file-input").addEventListener("change", async (event) => { await handleFiles([...event.target.files]); event.target.value = ""; });
  $("#upload-form").addEventListener("submit", (event) => event.preventDefault());
  $("#add-field").addEventListener("click", () => addFieldRow());
  $("#cancel-edit").addEventListener("click", resetTypeForm);
  $("#type-threshold").addEventListener("input", (event) => { $("#threshold-value").textContent = Number(event.target.value).toFixed(2); });
  $("#type-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const errorNode = $("#type-error");
    errorNode.textContent = "";
    try {
      await request("/api/types", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(buildTypePayload()) });
      await refreshAll();
      resetTypeForm();
      notify("Fiche enregistrée. Elle est immédiatement disponible.");
    } catch (error) { errorNode.textContent = error.message; }
  });
  $("#clear-examples").addEventListener("click", async () => {
    if (!state.examples.length || !confirm(`Effacer les ${state.examples.length} exemples d’apprentissage conservés sur cet ordinateur ?`)) return;
    try { await request("/api/examples", { method: "DELETE" }); await refreshExamples(); notify("Tous les exemples ont été effacés."); }
    catch (error) { notify(error.message, true); }
  });
  $("#export-csv").addEventListener("click", exportCsv);
  $("#export-json").addEventListener("click", exportJson);
  $("#ai-setup").addEventListener("click", setupAi);
  $("#quit-app").addEventListener("click", async () => {
    if (!confirm("Fermer OCR Local ? Les données d’apprentissage déjà enregistrées sont conservées.")) return;
    try {
      await request("/api/shutdown", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      document.body.innerHTML = `<main class="closed-screen"><div class="brand-mark">O</div><h1>OCR Local est fermé.</h1><p>Les données enregistrées restent sur cet ordinateur.</p></main>`;
    } catch (error) { notify(error.message, true); }
  });
}

async function handleFiles(files) {
  if (!files.length) return;
  const output = $("#results");
  const progress = $("#upload-progress");
  showPanel("traiter");
  for (let index = 0; index < files.length; index += 1) {
    const file = files[index];
    const engine = state.status?.vision_available
      ? "Tesseract rapide ; Qwen3-VL pour CNI ou champs manquants (peut prendre plusieurs minutes)"
      : "OCR local";
    progress.textContent = `${engine} ${index + 1}/${files.length} : ${file.name}`;
    try {
      const result = await processFile(file);
      output.prepend(renderResult(result));
      $("#export-toolbar").classList.remove("hidden");
    } catch (error) {
      const card = document.createElement("div");
      card.className = "upload-error";
      card.textContent = `${file.name} — ${error.message}`;
      output.prepend(card);
    }
  }
  progress.textContent = `Terminé : ${files.length} fichier${files.length > 1 ? "s" : ""} traité${files.length > 1 ? "s" : ""} sur cet ordinateur.`;
}

document.addEventListener("DOMContentLoaded", async () => {
  setupEvents();
  const [, , aiStatus] = await Promise.all([
    initStatus(),
    refreshAll().catch((error) => notify(error.message, true)),
    refreshAiStatus(),
  ]);
  if (aiStatus?.busy) monitorAiSetup().catch((error) => notify(error.message, true));
  addFieldRow();
});
