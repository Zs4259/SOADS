/* SOADS 接入桥：把模块 B 的请求与静态资源前缀适配到 /api/v1/schedule 挂载点。 */
(function () {
  'use strict';

  var embedded = window.parent !== window;
  if (embedded) document.documentElement.classList.add('embedded');

  var nativeFetch = window.fetch;
  if (typeof nativeFetch !== 'function') return;

  window.fetch = function (input, init) {
    if (
      typeof input === 'string' &&
      input.indexOf('/api/v1/') === 0 &&
      input.indexOf('/api/v1/schedule') !== 0
    ) {
      input = '/api/v1/schedule' + input.slice('/api/v1'.length);
    }
    return nativeFetch.call(window, input, init);
  };
})();
