// Cached catalogue entries use code/version. Connections and dashboard cards use program_*.
// Neither the route length nor a role name identifies an edition.
export const isRetiredSpecialist = (program) =>
  (program?.program_code ?? program?.code) === 'specialist_pilot' &&
  (program.program_version ?? program.version) === '2.3';

export const retiredSpecialistMessage =
  'Эта версия оценки больше недоступна для прохождения. В «Моих оценках» можно открыть сохранённые отчёты и новые назначения.';
export const isRetiredSpecialistError = (error) =>
  error?.status === 409 && error.code === 'SPECIALIST_DIALOGUE_RETIRED';
