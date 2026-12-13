(() => {
  const loopback = ["localhost", "127.0.0.1"].includes(location.hostname);
  if (!document.documentElement.dataset.itamServer && !loopback) return;
  if (!loopback && location.protocol === "http:") {
    const secure = new URL(location.href);
    secure.protocol = "https:";
    location.replace(secure.href);
    return;
  }
  const $ = (id) => document.getElementById(id);
  const esc = (value) => String(value ?? "").replace(/[&<>"']/g, (char) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
  const date = (timestamp) => new Date(timestamp * 1000).toLocaleString("ru-RU", {
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit"
  });
  const title = (course) => activities.find(({ id }) => id === course)?.title || course;
  const input = (label, name, extra = "") => '<label>' + label + '<input name="' + name + '" ' + extra + '></label>';
  const checkbox = (label, name, checked) => '<label class="itam-check"><input type="checkbox" name="' +
    name + '"' + (checked ? " checked" : "") + '> ' + label + '</label>';
  const options = (values) => values.map(([value, name]) =>
    '<option value="' + esc(value) + '">' + esc(name) + '</option>').join("");
  const choice = (label, name, values) => '<label>' + label + '<select required name="' + name +
    '">' + options(values) + '</select></label>';
  const hidden = (name, value) => '<input type="hidden" name="' + name + '" value="' + esc(value) + '">';
  const form = (action, contents, caption) => '<form class="itam-form" data-action="' + action + '">' + contents +
    '<button type="submit">' + caption + '</button></form>';
  const box = (heading, contents) => '<article><h2>' + heading + '</h2>' + contents + '</article>';
  const button = (label, run, value = "") => '<button data-run="' + run + '" data-value="' +
    esc(value) + '" type="button">' + label + '</button>';
  const textArea = (label, name, max, required = false, initial = "") => '<label>' + label +
    '<textarea name="' + name + '" maxlength="' + max + '"' + (required ? " required" : "") + '>' +
    esc(initial) + '</textarea></label>';
  const loading = '<p>Подключаем данные студента…</p>';
  const directionNames = ["Программирование", "Аналитика", "Дизайн"];
  const statuses = ["На проверке", "Принято", "Требует исправления"];
  const requestLabels = {
    contact: "Контакт для проекта", dating: "Знакомство по интересам", join: "Заявка в команду"
  };
  const requestStatus = { pending: "Ожидает ответа", accepted: "Принят", declined: "Отклонён", withdrawn: "Закрыт" };
  const resetSections = {
    summary: ["Сводка и записи на курсы", "Удаляет записи студентов на курсы, посещения и сданные работы. Все счётчики сводки обнуляются."],
    visits: ["Занятия и посещаемость", "Удаляет все занятия из расписания вместе с чекинами и отметками посещений."],
    tasks: ["Задания и сданные работы", "Удаляет задания, ответы студентов, статусы и комментарии."],
    certificates: ["Условия сертификатов", "Удаляет настроенные требования для всех курсов."]
  };
  let data = { user: null };
  let editProfile = null;
  let directoryMode = "contact";
  let selectedCodeLesson = null;
  let qrTimer = null;
  let codeEpoch = 0;
  let statusTimer;
  let loadEpoch = 0;
  let guestPending;
  let requestsPending = false;

  async function api(action, body) {
    const response = await fetch("/api/" + action, body === undefined ? {} : {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Действие не выполнено.");
    return result;
  }

  function notice(value, error = false) {
    const node = $("itam-status");
    node.textContent = value;
    node.classList.toggle("itam-error", error);
    node.hidden = false;
    clearTimeout(statusTimer);
    statusTimer = setTimeout(() => { node.hidden = true; }, error ? 10000 : 5500);
  }

  function useState(next) {
    data = next;
    mergeCatalog(data.catalog || []);
    enrolled.clear();
    plans.clear();
    for (const id of data.enrollments || []) enrolled.add(id);
    for (const id of data.plans || []) plans.add(id);
    attendance = data.lessons?.find((lesson) => lesson.course === "python" && lesson.at)?.method || null;
    renderCatalog();
    render();
    $("python-actions").hidden = true;
    const visited = data.lessons?.filter((lesson) => lesson.course === "python" && lesson.at).length || 0;
    const total = data.lessons?.filter((lesson) => lesson.course === "python").length || 0;
    $("lesson-label").textContent = "Занятия: " + visited + " из " + total;
    $("lessons").max = Math.max(total, 1);
    $("lessons").value = visited;
    const pythonTasks = data.tasks?.filter((task) => task.course === "python") || [];
    const accepted = pythonTasks.filter(({ status }) => status === "Принято").length;
    $("homework").previousElementSibling.textContent = "Домашки: " + accepted + " из " + pythonTasks.length + " принято";
    $("homework").max = Math.max(pythonTasks.length, 1);
    $("homework").value = accepted;
    const first = data.tasks?.find(({ status }) => status !== "Принято");
    $("today-deadline").textContent = first ? date(first.due) + " · " + first.title : "Нет открытых заданий.";
    renderWrapped();
    $("wrapped-visits").textContent = data.lessons?.filter(({ at }) => at).length || 0;
    drawAccount();
    drawProfiles();
    drawDirectory();
    drawTeams();
    drawStudies();
    drawRanking();
    drawOrganizer();
  }

  function mergeCatalog(entries) {
    addActivityCards(entries.map((activity) => ({
      ...activity, schedule: [activity.kind === "event" ? date(activity.starts) : activity.schedule, activity.room]
    })));
  }

  async function refresh() {
    const version = ++loadEpoch;
    let next = await api("state");
    if (next.session_mode !== "guest-v1") {
      throw new Error("Сайт подключён к старой версии сервера. Перезапусти server.py и обнови страницу.");
    }
    if (!next.user) {
      if (!guestPending) {
        const open = async () => {
          const current = await api("state");
          if (current.user) return current;
          if (current.auth_mode === "telegram") {
            const initData = window.Telegram?.WebApp?.initData;
            if (!initData) throw new Error("Открой «Мой ITAM» через меню Telegram-бота.");
            await api("telegram", { init_data: initData });
          } else {
            await api("guest", {});
          }
          return api("state");
        };
        guestPending = (navigator.locks ? navigator.locks.request("itam-student-session", open) : open())
          .finally(() => { guestPending = undefined; });
      }
      next = await guestPending;
    }
    if (version === loadEpoch) useState(next);
  }

  async function perform(action, body, message = "Сохранено.") {
    const result = await api(action, body);
    await refresh();
    notice(result.message || message);
    return result;
  }

  async function studentAction(action, values, message) {
    if (!data.user) await refresh();
    return perform(action, values, message);
  }

  function drawAccount() {
    $("account-content").innerHTML = data.admin
      ? box(esc(data.user.login), '<div class="itam-actions">' +
        button("Кабинет организатора", "organizer") + button("Выйти", "logout") + "</div>")
      : box("Вход организатора", '<form class="itam-form" data-action="auth">' +
        input("Логин", "login", 'required autocomplete="username" minlength="3" maxlength="30"') +
        input("Пароль", "password", 'required type="password" minlength="8" maxlength="128" autocomplete="current-password"') +
        '<button type="submit">Войти в кабинет</button></form>');
  }

  function drawProfiles() {
    const mount = $("shared-profiles");
    if (!data.user) {
      mount.innerHTML = box("Мои анкеты", loading);
      return;
    }
    const current = data.profiles.find(({ id }) => id === editProfile);
    const list = data.profiles.map((profile) => '<li>' + esc(profile.name) +
      (profile.visible ? " · видна участникам" : " · скрыта") + " " +
      button("Открыть", "profile", profile.id) + "</li>").join("");
    const value = (name) => 'value="' + esc(current?.[name]) + '"';
    mount.innerHTML = box("Мои анкеты", sessionLabel() + (list ? '<ul class="itam-list">' + list + '</ul>' :
      "<p>Здесь появятся сохранённые анкеты.</p>") + '<div class="itam-actions">' +
      button("Новая анкета", "profile") + button("Мои запросы", "inbox") +
      button("Посещения и сертификаты", "studies") + "</div>") +
      box(current ? "Редактировать анкету" : "Создать анкету", form("profile",
        hidden("id", current?.id ?? "") + input("Имя или псевдоним", "name", 'required maxlength="100" ' + value("name")) +
        input("Номер группы", "group_name", 'maxlength="32" ' + value("group_name")) +
        input("Навыки через запятую", "skills", 'maxlength="300" ' + value("skills")) +
        input("Желаемая роль", "role", 'maxlength="60" ' + value("role")) +
        '<label>Направление<select name="direction">' + options([["", "Без направления"], ...directionNames.map((x) => [x, x])]) +
        '</select></label>' + input("Фото JPEG или PNG", "image", 'type="file" accept="image/*"') +
        (current?.photo ? '<img class="student-photo" alt="Фото анкеты" src="' + esc(current.photo) + '">' : "") +
        input("Контакт для проекта", "contact", 'maxlength="80" ' + value("contact")) +
        '<p class="muted">В каталоге видны имя, фото, навыки, роль и направление. Номер группы остаётся у тебя. Контакт открывается после принятия запроса.</p>' +
        checkbox("Показывать анкету другим участникам", "visible", current?.visible) +
        checkbox("Участвовать в знакомствах по интересам", "dating", current?.dating), "Сохранить анкету") +
        (current ? button("Удалить анкету", "delete-profile", current.id) : "")) +
      box("Перенос анкет", '<p>Импортированные анкеты остаются скрытыми, пока ты сам их не опубликуешь.</p>' +
        (profiles.length ? button("Импортировать анкеты из этого браузера", "import-local") : "") +
        form("import-file", input("Файл старых анкет (JSON)", "file", 'required type="file" accept=".json,application/json"'), "Импортировать файл"));
    mount.querySelector('select[name="direction"]').value = current?.direction || "";
  }

  function sessionLabel() {
    if (!data.admin) return '<p class="muted">Твой студенческий сеанс · №' + data.user.id + '</p>';
    return '<p>Сейчас открыт режим организатора. Анкеты здесь принадлежат организатору.</p>' +
      '<div class="itam-actions">' + button("Перейти в режим студента", "student-mode") +
      (data.profiles.length ? button("Перенести анкеты в студенческий сеанс", "transfer-profiles") : '') + '</div>';
  }

  async function importProfiles(list) {
    if (!Array.isArray(list) || list.length > 100 || !list.length) {
      throw new Error("Нужен непустой список из не более чем 100 анкет.");
    }
    const cleaned = list.map((item) => {
      if (!item || typeof item.id !== "string" || !item.id || item.id.length > 80 ||
          typeof item.name !== "string" || !item.name.trim() || item.name.length > 100) {
        throw new Error("Некорректная запись в файле старых анкет.");
      }
      return { ...item, photo: typeof item.photo === "string" && item.photo.length <= 350000 &&
        /^data:image\/jpeg;base64,[a-z0-9+/=]+$/i.test(item.photo) ? item.photo : "" };
    });
    for (const item of cleaned) {
      await api("profile", {
        legacy: item.id, name: item.name, group_name: typeof item.group === "string" ? item.group.slice(0, 32) : "",
        photo: item.photo, direction: "", visible: false, dating: false
      });
    }
    await refresh();
    notice("Анкеты доступны в «Моих анкетах».");
  }

  function sendRequest(target, mode, team = 0) {
    const eligible = data.profiles.filter((p) => p.visible && (mode !== "dating" || p.dating));
    if (!eligible.length) return '<p class="muted">Опубликуй свою анкету' +
      (mode === "dating" ? " и включи знакомства по интересам" : "") + ', чтобы отправить запрос.</p>' +
      button("Открыть мою анкету", "publish-profile");
    const sender = eligible.length === 1 ? hidden("sender_profile", eligible[0].id) +
      '<p class="muted">Отправитель: ' + esc(eligible[0].name) + '</p>' :
      choice("От чьего имени", "sender_profile", eligible.map((p) => [p.id, p.name]));
    return form("request", hidden("receiver_profile", target) + hidden("mode", mode) +
      (team ? hidden("team", team) : "") + sender,
      mode === "join" ? "Подать заявку" : "Запросить контакт");
  }

  function drawDirectory() {
    const mount = $("shared-team");
    if (!data.user) {
      mount.innerHTML = box("Анкеты участников", loading);
      return;
    }
    const query = mount.querySelector("#shared-search")?.value || "";
    const match = mount.querySelector("#shared-role")?.value || "";
    const inbox = $("request-inbox");
    const profileHelp = !data.profiles.some((profile) => profile.visible)
      ? '<p>У тебя пока нет опубликованной анкеты. Она нужна, чтобы отправлять и получать запросы.</p>' +
        button("Опубликовать мою анкету", "publish-profile")
      : '<p class="muted">Чтобы отправить запрос, открой анкету другого участника ниже и нажми «Запросить контакт».</p>';
    mount.innerHTML = box("Мои запросы", sessionLabel() + profileHelp + '<div id="request-inbox" aria-live="polite"></div>') +
      box(directoryMode === "dating" ? "Знакомства по интересам" : "Анкеты участников",
      '<div class="itam-actions">' + button("Напарники", "mode", "contact") + button("Знакомства по интересам", "mode", "dating") +
      button("Обновить список", "refresh") +
      (directoryMode === "dating" ? button("Предложить участника", "suggest-peer") : "") +
      '</div><div class="itam-form">' + input("Имя или навык", "skill", 'id="shared-search" value="' + esc(query) + '"') +
      input("Роль", "role", 'id="shared-role" value="' + esc(match) + '"') +
      '</div><div id="shared-results"></div>');
    if (inbox) $("request-inbox").replaceWith(inbox);
    drawRequests();
    drawDirectoryResults();
  }

  function drawRequests() {
    const mount = $("request-inbox");
    if (!mount || !data.user) return;
    const opened = new Set([...mount.querySelectorAll("details[open]")].map((item) => item.id));
    const active = data.requests.filter(({ status }) => status === "pending" || status === "accepted");
    const incoming = active.filter(({ sender }) => sender !== data.user.id);
    const outgoing = active.filter(({ sender }) => sender === data.user.id);
    const history = data.requests.filter(({ status }) => status === "withdrawn" || status === "declined");
    const card = (request) => {
      const received = request.sender !== data.user.id;
      const waiting = request.status === "pending";
      const id = "contact-request-" + request.id;
      const decision = (value, label) => button(label, "respond", request.id + ":" + value);
      return '<details id="' + id + '"' + (opened.has(id) ? " open" : "") + '><summary>' +
        esc(request.peer) + ' · ' + requestStatus[request.status] + '</summary><p>' + requestLabels[request.mode] +
        ' · ' + (received ? "Входящий" : "Исходящий") + '</p>' +
        (request.contact ? '<p>Контакт: ' + esc(request.contact) + '</p>' : '') +
        '<div class="itam-actions">' +
        (received && waiting ? decision("accepted", "Принять") + decision("declined", "Отклонить") : "") +
        (request.status === "accepted" || (!received && waiting) ? decision("withdrawn", "Закрыть запрос") : "") +
        '</div></details>';
    };
    mount.innerHTML = '<h3>Входящие</h3>' + (incoming.map(card).join("") || '<p>Входящих запросов пока нет.</p>') +
      '<h3>Исходящие</h3>' + (outgoing.map(card).join("") || '<p>Исходящих запросов пока нет.</p>') +
      (history.length ? '<details id="request-history"' + (opened.has("request-history") ? " open" : "") +
        '><summary>История завершённых запросов · ' + history.length + '</summary>' +
        history.map(card).join("") + button("Очистить историю", "clear-requests") + '</details>' : "");
  }

  async function syncRequests() {
    if (requestsPending || !data.user || $("team").hidden || document.hidden) return;
    requestsPending = true;
    const user = data.user.id;
    const version = loadEpoch;
    try {
      const { requests } = await api("requests");
      if (data.user?.id === user && version === loadEpoch &&
          JSON.stringify(requests) !== JSON.stringify(data.requests)) {
        data.requests = requests;
        drawRequests();
      }
    } finally {
      requestsPending = false;
    }
  }

  function refreshRequests() {
    syncRequests().catch(() => {
      // The manual refresh button is available when the server is temporarily unreachable.
    });
  }

  function drawDirectoryResults() {
    const mount = $("shared-results");
    if (!mount) return;
    const query = $("shared-search").value.trim().toLocaleLowerCase("ru");
    const role = $("shared-role").value.trim().toLocaleLowerCase("ru");
    const skillTags = (profile) => profile.skills.toLocaleLowerCase("ru").split(/[,;]+/).map((tag) => tag.trim()).filter(Boolean);
    const mine = data.profiles.filter((p) => p.visible && p.dating);
    const myTags = new Set(mine.flatMap(skillTags));
    const myDirections = new Set(mine.map((p) => p.direction).filter(Boolean));
    const similarity = (p) => skillTags(p).filter((tag) => myTags.has(tag)).length + Number(myDirections.has(p.direction));
    const visible = data.directory.filter((p) => (directoryMode !== "dating" || p.dating) &&
      (p.name + " " + p.skills).toLocaleLowerCase("ru").includes(query) &&
      p.role.toLocaleLowerCase("ru").includes(role));
    if (directoryMode === "dating") visible.sort((a, b) => similarity(b) - similarity(a));
    mount.innerHTML = visible.map((p) => '<details data-similarity="' + similarity(p) + '"><summary>' + esc(p.name) + ' · ' + esc(p.role || "Роль не указана") +
      '</summary>' + (p.photo ? '<img class="student-photo" src="' + esc(p.photo) + '" loading="lazy" alt="Фото анкеты">' : "") +
      '<p>' + esc(p.skills || "Навыки не указаны") + '</p>' + sendRequest(p.id, directoryMode) + '</details>').join("") ||
      (data.directory.length ? "<p>Подходящих анкет пока нет.</p>" :
        "<p>Здесь появятся опубликованные анкеты других участников. Для проверки открой сайт во втором профиле браузера или в инкогнито.</p>");
  }

  function drawTeams() {
    const mount = $("hackathon-teams");
    mount.hidden = false;
    if (!data.user) {
      mount.innerHTML = '<h3>Команды хакатона</h3>' + loading;
      return;
    }
    const entries = data.teams.map((team) => '<details><summary>' + esc(team.title) + ' · участников: ' + team.members +
      '</summary><p>Кого ищут: ' + esc(team.looking_for) + '</p>' +
      (team.joined ? '<p>Ты в этой команде.</p>' :
        (team.owner_profile ? sendRequest(team.owner_profile, "join", team.id) :
          '<p>Капитан ещё не опубликовал анкету.</p>')) + '</details>').join("");
    mount.innerHTML = '<h3>Команды хакатона</h3>' + (entries || "<p>Команд пока нет.</p>") +
      (data.teams.some((team) => team.owner === data.user.id) ? "" :
        form("team", hidden("event", "hackathon") + input("Название команды", "title", 'required maxlength="120"') +
          input("Кого ищете", "looking_for", 'required maxlength="200"'), "Создать команду"));
  }

  function drawStudies() {
    const studies = $("local-studies");
    const deadlines = $("local-deadlines");
    if (!data.user) {
      studies.innerHTML = box("Учебные результаты", loading);
      deadlines.innerHTML = box("Задания", loading);
      $("study-home").hidden = true;
      return;
    }
    const todo = data.tasks.filter((task) => !task.status || task.status === "Требует исправления");
    const currentTime = Math.floor(Date.now() / 1000);
    const soon = currentTime + 2 * 86400;
    const reminders = todo.filter((task) => task.due <= soon).map((task) => '<p>' +
      (task.due < currentTime ? "Срок прошёл · " : "Скоро · ") + esc(task.title) + " · " + date(task.due) + '</p>');
    reminders.push(...data.lessons.filter((lesson) => !lesson.at && lesson.starts >= currentTime &&
      lesson.starts <= soon).map((lesson) => '<p>Занятие · ' + esc(lesson.title) + ' · ' + date(lesson.starts) + '</p>'));
    $("study-home").hidden = false;
    $("study-home").innerHTML = "<h2>Напоминания</h2>" + (reminders.join("") ||
      '<p>Ближайших занятий и открытых заданий на два дня нет.</p>') + button("Открыть задания", "deadlines");
    const history = data.lessons.filter(({ at, history_hidden }) => at && !history_hidden).map((lesson) => '<li>' + esc(title(lesson.course)) +
      ' · ' + esc(lesson.title) + ' · ' + date(lesson.at) + '</li>').join("");
    const hiddenHistory = data.lessons.some(({ history_hidden }) => history_hidden);
    const historyActions = (history ? button("Очистить историю", "history", "hide") : "") +
      (hiddenHistory ? button("Восстановить историю", "history", "show") : "");
    const upcoming = data.lessons.filter(({ at, checkin_open }) => !at && checkin_open);
    const checkin = upcoming.map((lesson) => '<details><summary>' + esc(lesson.title) + ' · ' + esc(title(lesson.course)) +
      '</summary>' + form("checkin", hidden("lesson", lesson.id) +
        input("Шестизначный код или содержимое QR", "value", 'required maxlength="200" autocomplete="off"') +
        '<label>Считать QR с фото<input type="file" accept="image/*" capture="environment" data-qr-photo></label>' +
        (window.Telegram?.WebApp?.platform && window.Telegram.WebApp.platform !== "unknown" ?
          button("Открыть сканер Telegram", "scan", lesson.id) : ""), "Подтвердить посещение") + '</details>').join("");
    const certificates = data.enrollments.map((course) => {
      const goal = data.goals.find((item) => item.course === course);
      const visits = data.lessons.filter((item) => item.course === course && item.at).length;
      const tasks = data.tasks.filter((item) => item.course === course && item.status === "Принято").length;
      return '<li>' + esc(title(course)) + ' · ' + (goal ?
        'посещения ' + visits + '/' + goal.visits + ', работы ' + tasks + '/' + goal.tasks +
        (visits >= goal.visits && tasks >= goal.tasks ? ' · условия выполнены' : ' · условия ещё не выполнены') :
        'условия ещё не заданы') + '</li>';
    }).join("");
    studies.innerHTML = box("Чекин", checkin || "<p>Открытых чекинов для твоих курсов нет.</p>") +
      box("История посещений", '<div id="visit-history">' +
        (history ? "<ul>" + history + "</ul>" : hiddenHistory ? "<p>Список посещений очищен.</p>" : "<p>Посещений пока нет.</p>") +
        (historyActions ? '<p class="muted">Очистка скрывает записи из этого списка. Баллы и журнал организатора сохраняются.</p>' +
          '<div class="itam-actions">' + historyActions + '</div>' : '') + '</div>') +
      box("Условия сертификатов", (certificates ? "<ul>" + certificates + "</ul>" : "<p>Сначала запишись на курс.</p>") +
        button("Информация о перезачёте", "credit"));
    deadlines.innerHTML = box("Учебные задания", data.tasks.map((task) => '<details><summary>' + esc(task.title) +
      ' · ' + esc(task.status || "Не сдано") + '</summary><p>' + esc(title(task.course)) + ' · до ' + date(task.due) +
      '</p><p class="itam-text">' + esc(task.instructions) + '</p>' +
      (task.feedback ? '<p class="itam-text">Комментарий: ' + esc(task.feedback) + '</p>' : '') +
      (!task.status || task.status === "Требует исправления" ?
        form("submit", hidden("task", task.id) + textArea("Ответ или ссылка на работу", "answer", 5000, true), "Сдать работу") : "") +
      '</details>').join("") || "<p>Задания появятся после записи на курс, когда организатор их добавит.</p>");
  }

  function drawRanking() {
    const mount = $("community-activities");
    if (!data.user) {
      mount.innerHTML = box("Сообщество", loading);
      return;
    }
    const score = data.ranking.find((p) => p.id === data.user.id)?.points || 0;
    const rewards = [
      data.lessons.some(({ at }) => at) && "Первый чекин",
      data.tasks.some(({ status }) => status === "Принято") && "Принята первая работа",
      score >= 100 && "100 звёзд"
    ].filter(Boolean);
    const groups = directionNames.map((name) => {
      const members = data.ranking.filter(({ direction }) => direction === name);
      return { name, count: members.length, score: members.length ?
        members.reduce((sum, member) => sum + member.points, 0) / members.length : 0 };
    }).sort((a, b) => b.score - a.score);
    mount.innerHTML = box("Знакомства по интересам", '<p>Здесь можно найти компанию для занятий и мероприятий.</p>' +
      button("Смотреть анкеты", "dating")) + box("Награды и рейтинг", '<p>Твои звёзды: <strong>' + score + '</strong> · ' +
      (rewards.join(", ") || "наград пока нет") + '</p><p class="muted">10 звёзд за подтверждённое посещение, 25 за принятую работу.</p><ol>' +
      data.ranking.map((p) => '<li>' + esc(p.name) + ' · ' + p.points + '</li>').join("") +
      '</ol>') + box("Битва направлений", '<p>Среднее число звёзд на участника направления.</p><ol>' +
      groups.map((group) => '<li>' + group.name + ' · ' + group.score.toFixed(1) + ' · участников: ' + group.count + '</li>').join("") + '</ol>');
  }

  function drawOrganizer() {
    const admin = data.admin;
    if (!admin) {
      $("organizer-content").replaceChildren();
      return;
    }
    const courses = choice("Курс", "course", activities.filter(({ kind }) => kind === "course").map(({ id, title }) => [id, title]));
    const fieldDate = (label, name) => input(label, name, 'required type="datetime-local"');
    const place = input("Аудитория или место", "room", 'required maxlength="120"');
    const description = textArea("Описание", "description", 2000, true);
    const newCourse = form("new-activity", hidden("kind", "course") +
      input("Название курса", "title", 'required maxlength="120"') +
      input("Расписание курса", "schedule", 'required maxlength="120" placeholder="Например, по средам в 18:00"') +
      place + description, "Создать курс");
    const newEvent = form("new-activity", hidden("kind", "event") +
      input("Название мероприятия", "title", 'required maxlength="120"') +
      fieldDate("Дата и время мероприятия", "starts") + place + description, "Создать мероприятие");
    const lessons = admin.lessons.map((lesson) => {
      const students = admin.students.filter(({ course }) => lesson.course === course);
      return '<details' + (selectedCodeLesson === lesson.id ? " open" : "") + '><summary>' +
        esc(lesson.title) + ' · ' + date(lesson.starts) + (lesson.checkin_open ? " · чекин открыт" : "") + '</summary>' +
        '<div class="itam-actions">' + button(lesson.checkin_open ? "Закрыть чекин" : "Открыть чекин", "toggle", lesson.id + ":" + (1 - lesson.checkin_open)) +
        (lesson.checkin_open ? button("Показать код и QR", "code", lesson.id) : "") + '</div>' +
        (selectedCodeLesson === lesson.id ? '<div id="admin-code" aria-live="polite"></div>' : "") +
        (students.length ? form("mark", hidden("lesson", lesson.id) +
          choice("Записанный студент", "student", students.map((student) => [student.id, student.student])), "Отметить вручную") : "") +
        '</details>';
    }).join("");
    const queue = admin.queue.map((item) => '<details><summary>' + esc(item.title) + ' · ' + esc(item.student) + ' · ' +
      esc(item.status) + '</summary><p class="itam-text">' + esc(item.answer) + '</p>' +
      form("review", hidden("task", item.task) + hidden("student", item.user_id) +
        choice("Статус", "status", [item.status, ...statuses.filter((s) => s !== item.status)].map((s) => [s,s])) +
        textArea("Комментарий", "feedback", 2000, false, item.feedback), "Сохранить проверку") + '</details>').join("");
    $("organizer-content").innerHTML = box("Сводка", '<p>Записей на курсы: ' + admin.students.length +
      ' · Посещений: ' + admin.visits.length + ' · Работ на проверке: ' +
      admin.queue.filter(({ status }) => status === "На проверке").length + '</p>') +
      box("Каталог", '<details><summary>Новый курс</summary>' + newCourse + '</details>' +
        '<details><summary>Новое мероприятие</summary>' + newEvent + '</details>') +
      box("Занятия и посещаемость", (lessons || '<p>Занятий пока нет.</p>') +
        form("new-lesson", courses + input("Название занятия", "title", 'required maxlength="120"') +
          fieldDate("Дата и время занятия", "starts"), "Создать занятие") +
        '<details><summary>Журнал посещений</summary><ul>' + admin.visits.map((p) =>
          '<li>' + esc(p.student) + ' · ' + esc(p.title) + ' · ' + date(p.at) + '</li>').join("") + '</ul></details>') +
      box("Задания и проверка", form("new-task", courses + input("Название задания", "title", 'required maxlength="120"') +
        textArea("Инструкция", "instructions", 2000, true) + fieldDate("Дедлайн", "due"), "Создать задание") +
        "<h3>Полученные работы</h3>" + (queue || "<p>Работ пока нет.</p>")) +
      box("Условия сертификата", '<ul>' + data.goals.map((goal) => '<li>' + esc(title(goal.course)) +
        ' · посещений: ' + goal.visits + ', работ: ' + goal.tasks + '</li>').join("") + '</ul>' +
        form("goal", courses + input("Нужно посещений", "visits", 'required type="number" min="0" max="100"') +
          input("Нужно принятых работ", "tasks", 'required type="number" min="0" max="100"'), "Сохранить условия")) +
      box("Очистка данных", '<details><summary>Выбрать разделы для очистки</summary>' +
        '<p>Очистка необратима и влияет на данные студентов. Курсы, мероприятия и анкеты сохраняются.</p>' +
        form("reset-history", Object.entries(resetSections).map(([name, [label, explanation]]) =>
          checkbox('<span><strong>' + label + '</strong><br><span class="muted">' + explanation + '</span></span>', name, false)
        ).join(""), "Очистить выбранное") + '</details>');
  }

  function stopCode() {
    clearTimeout(qrTimer);
    selectedCodeLesson = null;
    codeEpoch++;
  }

  async function showCode(lesson, version) {
    const result = await api("code", { lesson });
    if (version !== codeEpoch || selectedCodeLesson !== lesson) return;
    const mount = $("admin-code");
    if (!mount) return;
    mount.innerHTML = '<img width="220" height="220" src="' + esc(result.qr) +
      '" alt="Текущий QR-код занятия"><p class="itam-code"><strong>' + esc(result.code) +
      '</strong></p><p class="muted">Действует до ' + new Date(result.expires * 1000).toLocaleTimeString("ru-RU") + '</p>';
    qrTimer = setTimeout(() => showCode(lesson, version).catch((error) => notice(error.message, true)),
      Math.max(100, result.expires * 1000 - Date.now() + 120));
  }

  function nav(id) {
    if (id !== "organizer") stopCode();
    if (id === "team") {
      drawDirectory();
      refresh().catch((error) => notice(error.message, true));
    }
    if (id === "catalog" || id === "extras") {
      api("catalog").then(({ activities }) => {
        mergeCatalog(activities);
        renderCatalog();
      }).catch((error) => notice(error.message, true));
    }
    if (id === "extras" && data.user) $("wrapped-visits").textContent = data.lessons.filter(({ at }) => at).length;
  }

  window.itamLocal = {
    onPage: nav,
    enroll(course) {
      studentAction("enroll", { course }, "Ты записан на курс. Занятия доступны в «Моих курсах».")
        .catch((error) => notice(error.message, true));
    },
    plan(event, saved) {
      studentAction("plan", { event, saved }, saved ? "Добавлено в планы." : "Убрано из планов.")
        .catch((error) => notice(error.message, true));
    }
  };

  const profileTab = $("student-panel");
  for (const element of profileTab.children) element.hidden = element.id !== "shared-profiles";
  for (const element of $("team").children) element.hidden = !["H1", "DIV"].includes(element.tagName) ||
    element.tagName === "DIV" && element.id !== "shared-team";
  for (const element of $("deadlines").children) element.hidden = !["H1", "DIV"].includes(element.tagName);
  for (const id of ["account-open", "local-studies", "community-activities"]) $(id).hidden = false;
  $("account-open").addEventListener("click", () => openPage("account"));
  window.addEventListener("focus", refreshRequests);
  document.addEventListener("visibilitychange", refreshRequests);
  setInterval(refreshRequests, 3000);

  document.addEventListener("input", (event) => {
    if (["shared-search", "shared-role"].includes(event.target.id)) drawDirectoryResults();
  });
  document.addEventListener("change", async (event) => {
    const field = event.target;
    if (!field.matches("[data-qr-photo]") || !field.files[0]) return;
    let image;
    try {
      if (!("BarcodeDetector" in window)) throw new Error("Этот браузер не умеет читать QR с фото. Введи код.");
      image = await createImageBitmap(field.files[0]);
      const [result] = await new BarcodeDetector({ formats: ["qr_code"] }).detect(image);
      if (!result) throw new Error("QR не распознан. Попробуй другое фото или введи код.");
      field.form.elements.namedItem("value").value = result.rawValue;
      field.form.requestSubmit();
    } catch (error) {
      notice(error.message, true);
    } finally {
      image?.close();
    }
  });

  document.addEventListener("submit", async (event) => {
    const action = event.target.dataset.action;
    if (!action) return;
    event.preventDefault();
    const formData = new FormData(event.target);
    const values = Object.fromEntries(formData);
    const submitter = event.submitter;
    if (submitter) submitter.disabled = true;
    try {
      if (action === "auth") {
        await perform("login", values, "Вход выполнен.");
        openPage("organizer");
      } else if (action === "reset-history") {
        const sections = Object.keys(resetSections).filter((section) => formData.has(section));
        if (!sections.length) throw new Error("Выбери хотя бы один раздел.");
        const changes = sections.map((section) => resetSections[section].join(". ")).join("\n\n");
        if (!window.confirm(changes + "\n\nОчистить выбранные разделы? Восстановить данные через сайт не получится.")) return;
        if (sections.includes("summary") || sections.includes("visits")) stopCode();
        await perform(action, { sections, confirmed: true });
      } else if (action === "import-file") {
        if (values.file.size > 20_000_000) throw new Error("Файл больше 20 МБ.");
        await importProfiles(JSON.parse(await values.file.text()));
      } else if (action === "profile") {
        const previous = data.profiles.find((p) => p.id === Number(values.id));
        if (values.image.size > 15_000_000) throw new Error("Выбери фото размером до 15 МБ.");
        const photo = values.image.size ? await makeProfilePhoto(values.image) : previous?.photo || "";
        delete values.image;
        const result = await api(action, { ...values, id: values.id ? Number(values.id) : null,
          photo, visible: values.visible === "on", dating: values.dating === "on" });
        editProfile = result.id;
        await refresh();
        notice(values.visible === "on" ? "Анкета сохранена и видна другим участникам." : "Анкета сохранена. Сейчас она скрыта.");
      } else {
        for (const key of ["task", "lesson", "student", "sender_profile", "receiver_profile", "team", "visits", "tasks"]) {
          if (key in values) values[key] = Number(values[key]);
        }
        for (const key of ["starts", "due"]) {
          if (key in values) values[key] = Math.floor(new Date(values[key]).getTime() / 1000);
        }
        await perform(action, values, action === "request" ? "Запрос отправлен. Он в разделе «Исходящие»." : undefined);
        if (action === "request" && !$("team").hidden) $("shared-team").scrollIntoView();
      }
    } catch (error) {
      notice(error.message, true);
    } finally {
      if (submitter) submitter.disabled = false;
    }
  });

  document.addEventListener("click", async (event) => {
    const target = event.target.closest("[data-run]");
    if (!target) return;
    const value = target.dataset.value;
    try {
      switch (target.dataset.run) {
        case "organizer": openPage("organizer"); break;
        case "deadlines": openPage("deadlines"); break;
        case "studies": openPage("courses"); break;
        case "history": await perform("visit-history", { hidden: value === "hide" }); break;
        case "refresh": await refresh(); break;
        case "credit":
          openPage("services");
          $("credit-info").scrollIntoView();
          break;
        case "logout":
          stopCode();
          editProfile = null;
          await perform("logout", {}, "Выход выполнен.");
          openPage("today");
          break;
        case "profile":
          editProfile = value ? Number(value) : null;
          drawProfiles();
          break;
        case "inbox":
          openPage("team");
          break;
        case "publish-profile":
          editProfile = data.profiles[0]?.id ?? null;
          openPage("profile");
          document.querySelector('[data-profile-tab="student-panel"]').click();
          drawProfiles();
          document.querySelector('#shared-profiles [name="visible"]')?.focus();
          break;
        case "transfer-profiles": {
          if (!window.confirm("Перенести анкеты без истории запросов в студенческий сеанс этого браузера?")) break;
          const result = await api("transfer-profiles", {});
          editProfile = null;
          await perform("logout", {}, result.message);
          openPage("profile");
          break;
        }
        case "student-mode":
          editProfile = null;
          await perform("logout", {}, "Открыт студенческий сеанс.");
          openPage("profile");
          break;
        case "delete-profile":
          if (!window.confirm("Удалить анкету и закрыть её активные запросы?")) break;
          editProfile = null;
          await perform("delete-profile", { id: Number(value) });
          break;
        case "clear-requests":
          await perform("clear-requests", {});
          break;
        case "import-local": await importProfiles(profiles); break;
        case "dating":
          directoryMode = "dating";
          openPage("team");
          break;
        case "mode":
          directoryMode = value;
          drawDirectory();
          break;
        case "suggest-peer": {
          const candidates = [...document.querySelectorAll("#shared-results details")];
          const best = candidates.filter((candidate) => candidate.dataset.similarity === candidates[0]?.dataset.similarity);
          if (!best.length) throw new Error("Пока нет доступных участников.");
          const match = best[Math.floor(Math.random() * best.length)];
          match.open = true;
          match.scrollIntoView({ block: "nearest" });
          break;
        }
        case "respond": {
          const [id, decision] = value.split(":");
          await perform("respond", { id: Number(id), decision });
          break;
        }
        case "toggle": {
          const [lesson, open] = value.split(":");
          stopCode();
          await perform("toggle-lesson", { lesson: Number(lesson), open: open === "1" });
          break;
        }
        case "code":
          stopCode();
          selectedCodeLesson = Number(value);
          drawOrganizer();
          await showCode(selectedCodeLesson, codeEpoch);
          break;
        case "scan":
          window.Telegram.WebApp.showScanQrPopup({ text: "Сканируй QR занятия" }, (qr) => {
            perform("checkin", { lesson: Number(value), value: qr }).catch((error) => notice(error.message, true));
            return true;
          });
          break;
      }
    } catch (error) {
      notice(error.message, true);
    }
  });

  window.Telegram?.WebApp?.ready?.();
  drawAccount();
  refresh().catch((error) => notice(error.message, true));
})();
