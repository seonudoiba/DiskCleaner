/* Connects the page to the Rust side of Disk Cleaner (Tauri).
   The page calls window.pywebview.api.method(...args) and listens with
   window.dc.emit(event, data), so this maps both onto Tauri. */
(function () {
  var T = window.__TAURI__;
  if (!T || !T.core) return;
  var ready = T.event.listen("dc", function (e) {
    if (window.dc) window.dc.emit(e.payload.event, e.payload.data);
  });
  var api = new Proxy({}, {
    get: function (_, name) {
      return function () {
        var args = Array.prototype.slice.call(arguments);
        return ready.then(function () {
          return T.core.invoke("api", { method: String(name), args: args });
        });
      };
    },
  });
  window.pywebview = { api: api };
})();
