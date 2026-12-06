"use strict";

function createDeactivationSchedulePicker(onChange = () => {}) {
  const localISO = (date) => `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
  const displayDate = (date) => date.toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const minimum = new Date(today);
  minimum.setDate(minimum.getDate() + 1);
  const maximum = new Date(today);
  maximum.setDate(maximum.getDate() + 365);
  let period = "7_days";
  let dateValue = "";
  let month = new Date(minimum.getFullYear(), minimum.getMonth(), 1);

  const label = h("span", {}, "7 days");
  const trigger = h("button", { class: "deactivate-period-trigger", type: "button", "aria-expanded": "false" },
    label, h("span", { class: "deactivate-period-chevron", "aria-hidden": "true" }, "⌄"));
  const options = h("div", { class: "deactivate-period-drawer" });
  const calendar = h("div", { class: "deactivate-calendar", hidden: true });
  const selectedLabel = h("span", { class: "deactivate-chosen-date" }, "No date selected");
  const monthLabel = h("strong", { class: "deactivate-calendar-month" }, "");
  const grid = h("div", { class: "deactivate-calendar-grid", role: "grid", "aria-label": "Choose reactivation date" });
  const parseISO = (value) => {
    const [year, monthNumber, day] = value.split("-").map(Number);
    return new Date(year, monthNumber - 1, day);
  };
  let previous;
  let next;

  const updateDateLabel = () => {
    const formatted = dateValue ? displayDate(parseISO(dateValue)) : "No date selected";
    selectedLabel.textContent = formatted;
    if (period === "custom") label.textContent = dateValue ? displayDate(parseISO(dateValue)) : "Choose a date";
  };
  const drawCalendar = () => {
    monthLabel.textContent = month.toLocaleDateString(undefined, { month: "long", year: "numeric" });
    const first = new Date(month.getFullYear(), month.getMonth(), 1);
    const count = new Date(month.getFullYear(), month.getMonth() + 1, 0).getDate();
    const cells = [];
    for (let blank = 0; blank < first.getDay(); blank += 1) {
      cells.push(h("span", { class: "deactivate-calendar-empty", "aria-hidden": "true" }));
    }
    for (let day = 1; day <= count; day += 1) {
      const date = new Date(month.getFullYear(), month.getMonth(), day);
      const iso = localISO(date);
      const disabled = date < minimum || date > maximum;
      cells.push(h("button", {
        type: "button", role: "gridcell",
        class: "deactivate-calendar-day" + (iso === dateValue ? " selected" : ""),
        disabled, "aria-label": displayDate(date),
        "aria-pressed": iso === dateValue ? "true" : "false",
        onclick: () => { dateValue = iso; updateDateLabel(); drawCalendar(); onChange(); },
      }, String(day)));
    }
    while (cells.length % 7) cells.push(h("span", { class: "deactivate-calendar-empty", "aria-hidden": "true" }));
    grid.replaceChildren(
      h("div", { class: "deactivate-calendar-weekdays", role: "row" },
        ...["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map((day) => h("span", { role: "columnheader" }, day))),
      h("div", { class: "deactivate-calendar-days", role: "rowgroup" }, ...cells));
    previous.disabled = new Date(month.getFullYear(), month.getMonth() - 1, 1)
      < new Date(minimum.getFullYear(), minimum.getMonth(), 1);
    next.disabled = new Date(month.getFullYear(), month.getMonth() + 1, 1)
      > new Date(maximum.getFullYear(), maximum.getMonth(), 1);
  };
  previous = h("button", { class: "deactivate-calendar-nav", type: "button", "aria-label": "Previous month", onclick: () => {
    month = new Date(month.getFullYear(), month.getMonth() - 1, 1); drawCalendar();
  } }, "‹");
  next = h("button", { class: "deactivate-calendar-nav", type: "button", "aria-label": "Next month", onclick: () => {
    month = new Date(month.getFullYear(), month.getMonth() + 1, 1); drawCalendar();
  } }, "›");
  calendar.append(
    h("div", { class: "deactivate-calendar-header" }, h("span", {}, "REACTIVATION DATE"), selectedLabel),
    h("div", { class: "deactivate-calendar-toolbar" }, previous, monthLabel, next), grid);
  drawCalendar();

  const choices = [["7_days", "7 days"], ["1_month", "1 month"], ["6_months", "6 months"], ["custom", "Choose a date"]];
  options.replaceChildren(...choices.map(([value, text]) => h("button", {
    class: "deactivate-period-option" + (period === value ? " selected" : ""),
    type: "button", "data-value": value,
    onclick: () => {
      period = value;
      options.querySelectorAll("button").forEach((button) => button.classList.toggle("selected", button.dataset.value === value));
      trigger.setAttribute("aria-expanded", "false");
      options.classList.remove("open");
      if (value === "custom") {
        if (dateValue) month = new Date(parseISO(dateValue).getFullYear(), parseISO(dateValue).getMonth(), 1);
        calendar.hidden = false;
        drawCalendar();
        updateDateLabel();
      } else {
        dateValue = "";
        label.textContent = text;
        selectedLabel.textContent = "No date selected";
        calendar.hidden = true;
      }
      onChange();
    },
  }, text)));
  trigger.addEventListener("click", () => {
    const opening = trigger.getAttribute("aria-expanded") !== "true";
    trigger.setAttribute("aria-expanded", opening ? "true" : "false");
    options.classList.toggle("open", opening);
    onChange();
  });

  const element = h("div", { class: "deactivate-schedule-picker" }, trigger, options, calendar);
  return {
    element,
    isValid: () => period !== "custom" || Boolean(dateValue),
    value: () => ({
      period,
      custom_until: period === "custom" && dateValue
        ? Math.floor(new Date(`${dateValue}T23:59:59`).getTime() / 1000)
        : null,
    }),
  };
}
