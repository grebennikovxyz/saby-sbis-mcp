"use strict";
const el = id => document.getElementById(id);
const encode = data => btoa(String.fromCharCode(...new Uint8Array(data))).replaceAll("+","-").replaceAll("/","_").replace(/=+$/,"");
const decode = s => Uint8Array.from(atob(s.replaceAll("-","+").replaceAll("_","/")), c => c.charCodeAt(0));
async function start() {
  if (!location.hash) return;
  const fragment = location.hash.slice(1);
  history.replaceState(null, "", location.href.split("#")[0]);
  if (fragment.length > 8192) throw Error();
  const {repo,id,key} = JSON.parse(new TextDecoder().decode(decode(fragment)));
  if (repo !== document.querySelector("main").dataset.repo || !/^[a-f0-9]{32}$/.test(id)) throw Error();
  const publicKey = await crypto.subtle.importKey("spki", decode(key), {name:"RSA-OAEP",hash:"SHA-256"}, false, ["encrypt"]);
  if (publicKey.algorithm.modulusLength !== 3072) throw Error();
  const form = el("fields");
  form.hidden = false;
  el("status").textContent = "Открыт сеанс вашей установки. Браузер зашифрует данные здесь.";
  form.onsubmit = async event => {
    event.preventDefault();
    const button = form.querySelector("button"); button.disabled = true;
    try {
      const data = new TextEncoder().encode(JSON.stringify(Object.fromEntries(new FormData(form))));
      if (data.length > 18000) throw Error();
      const label = new TextEncoder().encode(repo+"/1:"+id);
      const aes = await crypto.subtle.generateKey({name:"AES-GCM",length:256},true,["encrypt"]);
      const iv = crypto.getRandomValues(new Uint8Array(12));
      const cipher = await crypto.subtle.encrypt({name:"AES-GCM",iv,additionalData:label},aes,data);
      const wrapped = await crypto.subtle.encrypt({name:"RSA-OAEP",label},publicKey,await crypto.subtle.exportKey("raw",aes));
      const body = new Uint8Array(12+cipher.byteLength); body.set(iv); body.set(new Uint8Array(cipher),12);
      const code = ["GP1",id,encode(wrapped),encode(body)].join(".");
      el("code").value = code; el("download").href = URL.createObjectURL(new Blob([code],{type:"text/plain"}));
      form.reset(); form.hidden = true; el("result").hidden = false;
      el("status").textContent = "Верните код в исходный личный чат или в терминал, где запустили подключение.";
    } catch { el("status").textContent = "Не удалось зашифровать данные. Повторите в современном браузере."; }
    finally { button.disabled = false; }
  };
  el("copy").onclick = async () => {
    try { await navigator.clipboard.writeText(el("code").value); el("copy").textContent = "Скопировано"; }
    catch { el("code").select(); }
  };
}
start().catch(() => { el("status").textContent = "Проверьте персональную ссылку или запросите новую."; });
