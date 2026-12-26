// Forms with data-confirm ask first; a select with data-autosubmit sends its form when it changes.
// The text comes from an attribute and is only ever shown, never run.
document.addEventListener("submit", (e) => {
  const question = e.target.dataset.confirm;
  if (question && !window.confirm(question)) e.preventDefault();
});
document.addEventListener("change", (e) => {
  if ("autosubmit" in e.target.dataset) e.target.form.submit();
});
