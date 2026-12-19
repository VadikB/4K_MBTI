const VERSION_RE = /^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$/;

export const isReleaseVersion = (value) =>
  typeof value === 'string' && value.trim() === value && VERSION_RE.test(value);

export const resolveReleaseVersion = (runtimeVersion, frontendVersion) => {
  if (!isReleaseVersion(runtimeVersion) || runtimeVersion === '0.0.0') return null;
  if (isReleaseVersion(frontendVersion) && runtimeVersion !== frontendVersion) {
    console.error(`Release mismatch: frontend ${frontendVersion}, backend ${runtimeVersion}`);
  }
  return runtimeVersion;
};
