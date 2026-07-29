// Подтверждение необратимых действий (ТЗ §40) и автоматическая подстановка CSRF-токена.
//
// Отдельным файлом, а не атрибутом onclick: CSP запрещает инлайновые
// скрипты, и это осознанно — именно запрет inline превращает найденную XSS
// из «выполнить что угодно» в «ничего».
document.addEventListener("submit", (event) => {
  const form = event.target;
  const message = form.dataset.confirm;
  if (message && !window.confirm(message)) {
    event.preventDefault();
    return;
  }

  // Автоматическая подстановка CSRF-токена из cookie affax_csrf перед отправкой любой HTML-формы
  const match = document.cookie.match(/(?:^|; )affax_csrf=([^;]*)/);
  if (match) {
    let csrfInput = form.querySelector('input[name="csrf_token"]');
    if (!csrfInput) {
      csrfInput = document.createElement("input");
      csrfInput.type = "hidden";
      csrfInput.name = "csrf_token";
      form.appendChild(csrfInput);
    }
    csrfInput.value = decodeURIComponent(match[1]);
  }
});
