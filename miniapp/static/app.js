(function () {
  const app = document.getElementById("app");
  const title = document.getElementById("title");
  const back = document.getElementById("back");
  const modal = document.getElementById("modal");
  const modalText = document.getElementById("modal-text");
  const modalYes = document.getElementById("modal-yes");
  const modalNo = document.getElementById("modal-no");

  const state = {
    token: "",
    section: "all",
    items: [],
    count: 0,
    confirmClear: "",
    sections: [],
    selecting: false,
    selected: new Set(),
    screen: "gallery",
    item: null,
    outfits: [],
    index: 0,
    notes: [],
    baseItemId: null,
    capsuleId: null,
    mannequinNote: "",
  };

  function thingsWord(count) {
    const number = Math.abs(count);
    if (number % 10 === 1 && number % 100 !== 11) return "вещь";
    if (number % 10 >= 2 && number % 10 <= 4 && !(number % 100 >= 12 && number % 100 <= 14)) return "вещи";
    return "вещей";
  }

  function releasePhotos(root) {
    (root || app).querySelectorAll("img[data-object-url]").forEach(function (img) {
      const objectUrl = img.getAttribute("data-object-url");
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      img.removeAttribute("data-object-url");
    });
  }

  function bindPhoto(img, url) {
    const serial = String(Number(img.getAttribute("data-serial") || "0") + 1);
    img.setAttribute("data-serial", serial);
    const previous = img.getAttribute("data-object-url");
    if (previous) {
      URL.revokeObjectURL(previous);
      img.removeAttribute("data-object-url");
    }
    img.removeAttribute("src");
    img.classList.add("pending");
    img.classList.remove("failed");
    fetch(url, { headers: { Authorization: "Bearer " + state.token } })
      .then(function (response) {
        if (!response.ok) throw new Error("image");
        return response.blob();
      })
      .then(function (blob) {
        if (!img.isConnected || img.getAttribute("data-serial") !== serial) return;
        const objectUrl = URL.createObjectURL(blob);
        img.setAttribute("data-object-url", objectUrl);
        img.src = objectUrl;
        img.classList.remove("pending");
      })
      .catch(function () {
        if (!img.isConnected || img.getAttribute("data-serial") !== serial) return;
        img.classList.remove("pending");
        img.classList.add("failed");
        img.removeAttribute("src");
      });
  }

  function hydratePhotos(root) {
    (root || app).querySelectorAll("img[data-photo]").forEach(function (img) {
      const url = img.getAttribute("data-photo");
      if (url) bindPhoto(img, url);
    });
  }

  function paint(html) {
    releasePhotos(app);
    app.innerHTML = html;
    hydratePhotos(app);
  }

  async function api(path, options) {
    const headers = Object.assign({ Authorization: "Bearer " + state.token }, (options && options.headers) || {});
    const response = await fetch(path, Object.assign({}, options || {}, { headers: headers }));
    const type = response.headers.get("content-type") || "";
    const body = type.indexOf("application/json") >= 0 ? await response.json() : null;
    return { ok: response.ok, status: response.status, body: body };
  }

  function setTitle(text) {
    title.textContent = text;
    back.hidden = state.screen === "gallery";
  }

  function readEntry() {
    const telegram = window.Telegram && window.Telegram.WebApp;
    const maxApp = window.WebApp;
    const telegramData = telegram && typeof telegram.initData === "string" ? telegram.initData : "";
    const maxData = maxApp && maxApp !== (telegram && telegram.WebApp) && typeof maxApp.initData === "string" ? maxApp.initData : "";
    if (telegram && telegram.ready) telegram.ready();
    if (telegram && telegram.expand) telegram.expand();
    if (maxApp && maxApp.ready) {
      try { maxApp.ready(); } catch (error) { /* мост может быть без ready */ }
    }
    if (telegramData) return { platform: "telegram", initData: telegramData };
    if (maxData) return { platform: "max", initData: maxData };
    const hash = window.location.hash ? window.location.hash.slice(1) : "";
    if (hash.indexOf("hash=") >= 0) return { platform: "max", initData: hash };
    return { platform: "", initData: "" };
  }

  function ask(text, yesLabel) {
    modalText.textContent = text;
    modalYes.textContent = yesLabel || "Удалить";
    modal.hidden = false;
    return new Promise(function (resolve) {
      function close(answer) {
        modal.hidden = true;
        modalYes.onclick = null;
        modalNo.onclick = null;
        resolve(answer);
      }
      modalYes.onclick = function () { close(true); };
      modalNo.onclick = function () { close(false); };
    });
  }

  function renderGallery() {
    state.screen = "gallery";
    setTitle("Гардероб");
    const chips = state.sections.map(function (section) {
      const on = section.code === state.section ? " on" : "";
      return '<button type="button" class="chip' + on + '" data-section="' + section.code + '">' + section.label + "</button>";
    }).join("");
    const tiles = state.items.map(function (item) {
      const on = state.selected.has(item.id) ? " on" : "";
      const mark = state.selecting ? '<span class="mark"></span>' : "";
      return '<button type="button" class="tile' + on + '" data-id="' + item.id + '"><img alt="" class="pending" data-photo="/miniapp/api/photos/items/' + item.id + '">' + mark + "</button>";
    }).join("");
    const empty = state.items.length ? "" : '<p class="muted">В этом разделе пусто.</p>';
    const selectLabel = state.selecting ? "Готово" : "Выбрать";
    const selectedCount = state.selected.size;
    const deleteSelected = state.selecting
      ? '<button type="button" class="danger" id="delete-selected" ' + (selectedCount ? "" : "disabled") + ">Удалить выбранные (" + selectedCount + ")</button>"
      : "";
    paint(
      '<div class="chips">' + chips + "</div>" +
      empty +
      '<div class="grid">' + tiles + "</div>" +
      '<div class="bar">' +
      '<button type="button" class="primary" id="make-outfit">Собрать образ</button>' +
      '<button type="button" class="ghost" id="select-mode">' + selectLabel + "</button>" +
      deleteSelected +
      '<button type="button" class="danger" id="clear-all">Очистить весь гардероб</button>' +
      '<button type="button" class="ghost" id="open-capsules">Капсулы</button>' +
      "</div>");
  }

  function renderItem() {
    state.screen = "item";
    const item = state.item;
    setTitle(item.title || "Вещь");
    paint(
      '<div class="hero"><img alt="" class="pending" data-photo="/miniapp/api/photos/items/' + item.id + '"></div>' +
      '<p class="caption">' + escapeText(item.caption || "") + "</p>" +
      '<div class="actions">' +
      '<button type="button" class="primary" id="outfit-from-item">Собрать образ с этой вещью</button>' +
      '<button type="button" class="danger" id="delete-item">Удалить</button>' +
      "</div>");
  }

  function renderOccasions() {
    state.screen = "occasions";
    setTitle("Повод");
    paint('<p class="muted">Куда ты сегодня идёшь?</p><div class="actions" id="occasion-list"></div>');
  }

  function renderGender(payload) {
    state.screen = "gender";
    setTitle("Силуэт");
    const buttons = (payload.options || []).map(function (option) {
      return '<button type="button" class="primary" data-gender="' + option.code + '">' + option.label + "</button>";
    }).join("");
    paint('<p class="caption">' + escapeText(payload.question || "") + '</p><div class="actions">' + buttons + "</div>");
  }

  function renderOutfits(payload) {
    state.screen = "outfits";
    state.outfits = payload.outfits || [];
    state.notes = payload.notes || [];
    if (state.index >= state.outfits.length) state.index = 0;
    const current = state.outfits[state.index];
    if (!current) {
      paint('<p class="muted">' + escapeText(payload.error || "Не получилось показать образы.") + "</p>");
      setTitle("Образ");
      return;
    }
    setTitle(current.title || "Образ");
    const dots = state.outfits.map(function (_item, index) {
      return '<i class="' + (index === state.index ? "on" : "") + '"></i>';
    }).join("");
    const notes = state.notes.map(function (note) {
      return '<p class="note">' + escapeText(note) + "</p>";
    }).join("");
    const mannequin = state.mannequinNote ? '<p class="note">' + escapeText(state.mannequinNote) + "</p>" : "";
    paint(
      '<div class="outfit"><div class="swipe" id="swipe"><img alt="" class="pending" data-photo="/miniapp/api/outfits/' + current.outfit_id + '/image"></div>' +
      '<div class="dots">' + dots + "</div>" +
      '<p class="caption">' + escapeText(current.description || "") + "</p></div>" +
      notes + mannequin +
      '<div class="actions">' +
      '<button type="button" class="primary" id="save-outfit">Сохранить</button>' +
      '<button type="button" class="ghost" id="mannequin">На манекене</button>' +
      '<button type="button" class="ghost" id="gaps">Чего не хватает</button>' +
      '<button type="button" class="ghost" id="other">Подобрать другие</button>' +
      "</div>");
    const swipe = document.getElementById("swipe");
    let startX = 0;
    swipe.addEventListener("touchstart", function (event) { startX = event.touches[0].clientX; }, { passive: true });
    swipe.addEventListener("touchend", function (event) {
      const delta = event.changedTouches[0].clientX - startX;
      if (delta < -40) moveOutfit(1);
      if (delta > 40) moveOutfit(-1);
    });
  }

  function renderMessage(text, extra) {
    paint('<p class="caption">' + escapeText(text) + "</p>" + (extra || ""));
  }

  function escapeText(value) {
    return String(value)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;");
  }

  async function loadGallery() {
    const result = await api("/miniapp/api/wardrobe?section=" + encodeURIComponent(state.section));
    if (!result.ok) {
      renderMessage("Не получилось открыть гардероб.");
      return;
    }
    state.items = result.body.items || [];
    state.sections = result.body.sections || [];
    state.count = result.body.count || state.items.length;
    state.confirmClear = result.body.confirm_clear || "";
    renderGallery();
  }

  async function openItem(itemId) {
    const result = await api("/miniapp/api/items/" + itemId);
    if (!result.ok) {
      renderMessage("Этой вещи уже нет.");
      return;
    }
    state.item = result.body.item;
    renderItem();
  }

  async function startOutfits() {
    const result = await api("/miniapp/api/outfits", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        occasion: state.occasion,
        base_item_id: state.baseItemId,
        capsule_id: state.capsuleId,
      }),
    });
    if (!result.body) {
      renderMessage("Не получилось подобрать образ.");
      return;
    }
    if (result.body.need_gender) {
      renderGender(result.body);
      return;
    }
    state.baseItemId = null;
    state.capsuleId = null;
    if (result.body.paywall) {
      state.screen = "outfits";
      setTitle("Образ");
      renderMessage(result.body.text || "");
      return;
    }
    if (!result.ok || result.body.error) {
      state.screen = "outfits";
      setTitle("Образ");
      renderMessage(result.body.error || "Не получилось подобрать образ.");
      return;
    }
    state.index = 0;
    state.mannequinNote = "";
    renderOutfits(result.body);
  }

  async function showOccasions() {
    const result = await api("/miniapp/api/occasions");
    renderOccasions();
    const box = document.getElementById("occasion-list");
    (result.body && result.body.occasions || []).forEach(function (occasion) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "primary";
      button.textContent = occasion.title;
      button.onclick = function () {
        state.occasion = occasion.code;
        startOutfits();
      };
      box.appendChild(button);
    });
  }

  function moveOutfit(step) {
    if (!state.outfits.length) return;
    state.index = (state.index + step + state.outfits.length) % state.outfits.length;
    renderOutfits({ outfits: state.outfits, notes: state.notes });
  }

  async function showCapsules() {
    state.screen = "capsules";
    setTitle("Капсулы");
    const result = await api("/miniapp/api/capsules");
    const rows = (result.body && result.body.capsules) || [];
    if (!rows.length) {
      renderMessage("Капсул пока нет.");
      return;
    }
    paint(rows.map(function (capsule) {
      return '<article class="card" data-capsule="' + capsule.id + '">' +
        '<img alt="" class="pending" data-photo="/miniapp/api/capsules/' + capsule.id + '/collage">' +
        '<div class="actions"><p>' + escapeText(capsule.name) + "</p>" +
        '<button type="button" class="primary" data-capsule-outfit="' + capsule.id + '">Собрать образ из этой капсулы</button></div></article>';
    }).join(""));
  }

  back.onclick = function () {
    state.selecting = false;
    state.selected.clear();
    state.baseItemId = null;
    state.capsuleId = null;
    loadGallery();
  };

  app.addEventListener("click", async function (event) {
    const section = event.target.closest("[data-section]");
    if (section) {
      state.section = section.getAttribute("data-section");
      state.selected.clear();
      await loadGallery();
      return;
    }
    const tile = event.target.closest(".tile");
    if (tile) {
      const itemId = Number(tile.getAttribute("data-id"));
      if (state.selecting) {
        if (state.selected.has(itemId)) state.selected.delete(itemId);
        else state.selected.add(itemId);
        renderGallery();
      } else {
        await openItem(itemId);
      }
      return;
    }
    if (event.target.id === "select-mode") {
      state.selecting = !state.selecting;
      if (!state.selecting) state.selected.clear();
      renderGallery();
      return;
    }
    if (event.target.id === "delete-selected") {
      const ids = Array.from(state.selected);
      const agreed = await ask("Удалить " + ids.length + " " + thingsWord(ids.length) + "?");
      if (!agreed) return;
      await api("/miniapp/api/items/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: ids }),
      });
      state.selected.clear();
      state.selecting = false;
      await loadGallery();
      return;
    }
    if (event.target.id === "clear-all") {
      const agreed = await ask(state.confirmClear || "Удалить все вещи?");
      if (!agreed) return;
      await api("/miniapp/api/wardrobe/clear", { method: "POST" });
      state.selected.clear();
      await loadGallery();
      return;
    }
    if (event.target.id === "make-outfit") {
      state.baseItemId = null;
      state.capsuleId = null;
      await showOccasions();
      return;
    }
    if (event.target.id === "outfit-from-item" && state.item) {
      state.baseItemId = state.item.id;
      state.capsuleId = null;
      await showOccasions();
      return;
    }
    if (event.target.id === "delete-item" && state.item) {
      const agreed = await ask("Удалить эту вещь?");
      if (!agreed) return;
      await api("/miniapp/api/items/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: [state.item.id] }),
      });
      await loadGallery();
      return;
    }
    if (event.target.id === "open-capsules") {
      await showCapsules();
      return;
    }
    const capsuleOutfit = event.target.closest("[data-capsule-outfit]");
    if (capsuleOutfit) {
      state.capsuleId = Number(capsuleOutfit.getAttribute("data-capsule-outfit"));
      state.baseItemId = null;
      await showOccasions();
      return;
    }
    if (event.target.id === "save-outfit") {
      const current = state.outfits[state.index];
      if (!current) return;
      const result = await api("/miniapp/api/outfits/" + current.outfit_id + "/save", { method: "POST" });
      state.mannequinNote = (result.body && result.body.text) || "Сохранила.";
      renderOutfits({ outfits: state.outfits, notes: state.notes });
      return;
    }
    if (event.target.id === "gaps") {
      const current = state.outfits[state.index];
      if (!current) return;
      const result = await api("/miniapp/api/outfits/" + current.outfit_id + "/gaps", { method: "POST" });
      const body = result.body || {};
      const lines = (body.items || []).map(function (item) {
        const links = (item.links || []).map(function (link) {
          return '<a class="link" href="' + escapeText(link.url) + '" target="_blank" rel="noopener">' + escapeText(link.name) + "</a>";
        }).join("");
        return "<p><strong>" + escapeText(item.title) + "</strong><br>" + links + "</p>";
      }).join("");
      state.screen = "gaps";
      setTitle("Чего не хватает");
      renderMessage(body.intro || body.error || "", lines);
      return;
    }
    if (event.target.id === "other") {
      state.mannequinNote = "Подбираю другие…";
      renderOutfits({ outfits: state.outfits, notes: state.notes });
      const result = await api("/miniapp/api/outfits/other", { method: "POST" });
      if (result.body && result.body.paywall) {
        state.screen = "outfits";
        setTitle("Образ");
        renderMessage(result.body.text || "");
        return;
      }
      if (result.body && result.body.outfits) {
        state.index = 0;
        state.mannequinNote = "";
        renderOutfits(result.body);
        return;
      }
      renderMessage((result.body && result.body.error) || "Не получилось подобрать другие.");
      return;
    }
    if (event.target.id === "mannequin") {
      const current = state.outfits[state.index];
      if (!current) return;
      state.mannequinNote = "Собираю образ на манекене…";
      renderOutfits({ outfits: state.outfits, notes: state.notes });
      const result = await api("/miniapp/api/outfits/" + current.outfit_id + "/mannequin", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({}),
      });
      await showMannequin(current, result.body || {});
      return;
    }
    const gender = event.target.closest("[data-gender]");
    if (gender) {
      await api("/miniapp/api/profile/gender", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ gender: gender.getAttribute("data-gender") }),
      });
      if (!state.occasion) await showOccasions();
      else await startOutfits();
    }
  });

  async function showMannequin(current, body) {
    if (body.need_gender) {
      renderGender(body);
      return;
    }
    if (body.paywall) {
      renderMessage(body.text || "");
      return;
    }
    if (body.weak) {
      state.screen = "outfits";
      setTitle("На манекене");
      const improve = body.can_improve ? '<button type="button" class="primary" id="improve">Улучшить образ</button>' : "";
      paint('<p class="caption">' + escapeText(body.text || "") + '</p><div class="actions">' +
        improve +
        '<button type="button" class="ghost" id="draw-anyway">Всё равно нарисовать</button>' +
        '<button type="button" class="ghost" id="skip-draw">Отмена</button></div>');
      const improveButton = document.getElementById("improve");
      if (improveButton) {
        improveButton.onclick = async function () {
          const next = await api("/miniapp/api/outfits/" + current.outfit_id + "/mannequin", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ improve: true }),
          });
          state.mannequinNote = (next.body && (next.body.text || next.body.question)) || "";
          if (next.body && next.body.improved) {
            current.description = next.body.description || current.description;
          }
          renderOutfits({ outfits: state.outfits, notes: state.notes });
        };
      }
      document.getElementById("draw-anyway").onclick = async function () {
        state.mannequinNote = "Собираю образ на манекене…";
        renderOutfits({ outfits: state.outfits, notes: state.notes });
        const next = await api("/miniapp/api/outfits/" + current.outfit_id + "/mannequin", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ force: true }),
        });
        await showMannequin(current, next.body || {});
      };
      document.getElementById("skip-draw").onclick = function () {
        state.mannequinNote = "Манекен не рисую.";
        renderOutfits({ outfits: state.outfits, notes: state.notes });
      };
      return;
    }
    if (body.ready) {
      state.mannequinNote = body.text || "Твой образ на манекене";
      const view = { outfits: state.outfits, notes: state.notes };
      renderOutfits(view);
      const image = document.querySelector(".swipe img");
      if (image) bindPhoto(image, "/miniapp/api/outfits/" + current.outfit_id + "/mannequin");
      return;
    }
    state.mannequinNote = body.text || "Не удалось собрать образ на манекене. Попробуйте чуть позже.";
    renderOutfits({ outfits: state.outfits, notes: state.notes });
  }

  async function boot() {
    const entry = readEntry();
    if (!entry.initData) {
      setTitle("Гардероб");
      renderMessage("Открой гардероб из бота ещё раз.");
      return;
    }
    const session = await fetch("/miniapp/api/session", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ platform: entry.platform, initData: entry.initData }),
    });
    if (!session.ok) {
      renderMessage("Не получилось войти. Открой гардероб из бота ещё раз.");
      return;
    }
    const payload = await session.json();
    state.token = payload.token || "";
    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, "", "/miniapp/");
    }
    await loadGallery();
  }

  boot();
})();
