// Fill the sign-up timezone from the device; the server still validates it.
(function () {
  var field = document.getElementById("id_timezone");
  var zone = window.Intl && Intl.DateTimeFormat().resolvedOptions().timeZone;
  if (field && zone) field.value = zone;
})();
