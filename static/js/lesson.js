let player;
let lastSent = 0;
function onYouTubeIframeAPIReady() {
  player = new YT.Player('player', {
    videoId: window.lessonConfig.videoId,
    playerVars: {rel: 0, modestbranding: 1},
    events: {onReady: () => setInterval(saveProgress, 10000), onStateChange: e => {if (e.data === YT.PlayerState.PAUSED || e.data === YT.PlayerState.ENDED) saveProgress();}}
  });
}
async function saveProgress() {
  if (!player || typeof player.getDuration !== 'function') return;
  const duration = player.getDuration();
  if (!duration) return;
  const percent = Math.min(100, player.getCurrentTime() / duration * 100);
  if (percent < lastSent + .5 && percent < 74.5) return;
  lastSent = percent;
  try {
    const response = await fetch(`/api/lessons/${window.lessonConfig.lessonId}/progress`, {
      method: 'POST', headers: {'Content-Type':'application/json','X-CSRF-Token':window.lessonConfig.csrf}, body: JSON.stringify({percent})
    });
    if (!response.ok) return;
    const data = await response.json();
    document.getElementById('progressBar').style.width = data.percent + '%';
    document.getElementById('progressText').textContent = Math.round(data.percent) + '%';
    if (data.eligible && window.lessonConfig.quizUrl) {
      const button = document.getElementById('quizButton');
      if (button) { const link=document.createElement('a'); link.className='button block'; link.href=window.lessonConfig.quizUrl; link.textContent='Làm bài kiểm tra'; button.replaceWith(link); }
    }
  } catch (_) {}
}
