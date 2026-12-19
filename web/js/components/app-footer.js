export const initAppFooter = ({ privacyPolicyUrl, personalDataConsentUrl }) => {
  const footer = document.querySelector('.app-footer');
  const year = footer.querySelector('[data-app-footer-year]');
  const release = footer.querySelector('[data-app-footer-release]');
  const number = release.querySelector('[data-app-release-number]');

  year.textContent = String(new Date().getFullYear());
  if (privacyPolicyUrl) footer.querySelector('[data-footer-document="privacy"]').href = privacyPolicyUrl;
  footer.querySelector('[data-footer-document="consent"]').href = personalDataConsentUrl;

  return (version) => {
    number.textContent = version ?? '';
    release.hidden = !version;
  };
};
