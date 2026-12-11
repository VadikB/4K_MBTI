import { state, setCurrentScreen, persistAssessmentContext } from '../../state.js';
import { hideAllPanels, syncUrlState } from '../../router.js';
import { readApiResponse } from '../../api.js';
import { escapeHtml as escape } from '../../utils/format.js';
import { initializeM5Lab } from './m5-lab.js';

export const openAdminPromptLab = async () => {
  setCurrentScreen('admin-prompt-lab'); persistAssessmentContext(); syncUrlState('admin-prompt-lab');
  hideAllPanels();
  const panel=document.getElementById('admin-prompt-lab-panel');
  panel.classList.remove('hidden');
  await initializeM5Lab();
  const library=panel.querySelector('[data-prompt-library]');
  const owner=state.pendingUser?.id,epoch=state.identityEpoch;
  try {
    const model=await readApiResponse(await fetch('/users/admin/prompt-lab',{credentials:'same-origin'}),'Не удалось загрузить сохранённые промпты.');
    if(state.pendingUser?.id!==owner||state.identityEpoch!==epoch)return;
    library.innerHTML=(model.prompts||[]).map((prompt)=>'<details><summary>'+escape(prompt.name)+'</summary><pre style="white-space:pre-wrap">'+escape(prompt.prompt_text)+'</pre></details>').join('');
  } catch(error) { library.textContent=error.message; }
};
