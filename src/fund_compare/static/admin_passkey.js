const passkeyPanel = document.getElementById("admin-passkey");
const passkeyForm = passkeyPanel.querySelector("form");
const passkeyMessage = passkeyPanel.querySelector("[role='alert']");
const passkeySubmit = passkeyPanel.querySelector("button");

async function postPasskey(url, body) {
  const result = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRFToken": passkeyPanel.dataset.csrf },
    body: JSON.stringify(body),
  });
  const data = await result.json();
  if (!result.ok) throw new Error(data.error || "관리자 인증을 완료하지 못했어요.");
  return data;
}

passkeyForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  passkeySubmit.disabled = true;
  passkeyMessage.hidden = true;
  try {
    if (!window.PublicKeyCredential?.parseCreationOptionsFromJSON ||
        !window.PublicKeyCredential?.parseRequestOptionsFromJSON) {
      throw new Error("패스키를 지원하는 최신 브라우저에서 열어 주세요.");
    }
    const code = passkeyForm.elements.namedItem("enrollment-code");
    const { purpose, options } = await postPasskey(passkeyPanel.dataset.optionsUrl, {
      enrollment_code: code?.value,
    });
    let credential;
    if (purpose === "register") {
      const publicKey = PublicKeyCredential.parseCreationOptionsFromJSON(options);
      credential = await navigator.credentials.create({ publicKey });
    } else {
      const publicKey = PublicKeyCredential.parseRequestOptionsFromJSON(options);
      credential = await navigator.credentials.get({ publicKey });
    }
    if (!credential) throw new Error("패스키 요청이 완료되지 않았어요.");
    const { next } = await postPasskey(passkeyPanel.dataset.finishUrl, { credential: credential.toJSON() });
    if (code) code.value = "";
    window.location.assign(next);
  } catch (error) {
    passkeyMessage.textContent = error.name === "NotAllowedError"
      ? "패스키 인증이 취소되었거나 시간이 지났어요. 다시 시도해 주세요."
      : error.message;
    passkeyMessage.hidden = false;
  } finally {
    passkeySubmit.disabled = false;
  }
});
