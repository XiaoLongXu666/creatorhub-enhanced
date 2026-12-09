// Observe the first-party SDK; never encrypt, construct or dispatch a message.
({key, publicKey}) => {
  const chunks = window.webpackChunkxhs_pc_web;
  if (!chunks || typeof chunks.push !== 'function') throw Error('xhs_native_sdk_unavailable');
  let require;
  chunks.push([[key], {}, loader => { require = loader; }]);
  if (!require) throw Error('xhs_native_sdk_unavailable');
  const forge = require(52336);
  const proto = require(22306)?.u?.xiaohongshu?.bifrost?.rrmp;
  if (typeof forge?.pki?.publicKeyFromPem !== 'function'
      || typeof proto?.ChatOneMessage?.decode !== 'function'
      || typeof proto?.ChatACK?.decode !== 'function') throw Error('xhs_native_schema_unavailable');
  const original = forge.pki.publicKeyFromPem;
  const pairs = [], keys = [];
  let overflow = false, used = false;
  const bytes = s => {
    if (typeof s !== 'string' || s.length > 65536 || [...s].some(c => c.charCodeAt(0) > 255))
      throw Error('xhs_native_binary_invalid');
    return Uint8Array.from(s, c => c.charCodeAt(0));
  };
  function observePem(...args) {
    const rsa = original.apply(this, args);
    if (String(args[0]).replace(/-----[^-]+-----|\s/g, '') !== publicKey) return rsa;
    const encrypt = rsa.encrypt;
    function observeEncrypt(...params) {
      const result = encrypt.apply(this, params); // original arguments/output unchanged
      if (!used && params[1] === 'RSAES-PKCS1-V1_5') {
        if (pairs.length >= 64) overflow = true;
        else pairs.push([params[0], result]);
      }
      return result;
    }
    rsa.encrypt = observeEncrypt;
    keys.push({rsa, encrypt, observeEncrypt});
    return rsa;
  }
  forge.pki.publicKeyFromPem = observePem;
  Object.defineProperty(window, key, {configurable: true, value: {
    claim(ciphertext) {
      if (used || overflow || !pairs.length || pairs.map(p => p[1]).join('') !== ciphertext)
        throw Error('xhs_native_ciphertext_unbound');
      used = true;
      const plaintext = pairs.map(p => p[0]).join('');
      pairs.length = 0;
      const envelope = proto.ChatOneMessage.decode(bytes(plaintext));
      const m = envelope.chatSendMessage;
      if (envelope.version !== 1 || envelope.element !== 'chatSendMessage' || !m
          || m.token || m.command || m.refId) throw Error('xhs_native_message_shape_unverified');
      return {sender: m.sender, receiver: m.receiver, text: m.content,
        content_type: m.contentType, group_chat: m.groupChat, client_id: m.mid};
    },
    ack(raw) {
      const a = proto.ChatACK.decode(bytes(raw));
      return {client_id: a.mid, message_id: a.messageid, code: a.code,
        message: a.msg, store_id: String(a.storeid || '')};
    },
    dispose() {
      if (forge.pki.publicKeyFromPem === observePem) forge.pki.publicKeyFromPem = original;
      for (const k of keys) if (k.rsa.encrypt === k.observeEncrypt) k.rsa.encrypt = k.encrypt;
      pairs.length = 0;
      delete window[key];
    }
  }});
  return true;
}
