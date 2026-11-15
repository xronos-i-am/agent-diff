// Всплывающее уведомление в правом нижнем углу экрана.
export function Toast({message}: {message: string | null}) {
  return (
    <div id="toast" class="toast toast-end toast-bottom z-40" style={{display: message ? 'flex' : 'none'}}>
      <div class="alert bg-base-200 border border-base-content/20 shadow-lg text-sm py-2 px-3">
        <span>{message ?? ''}</span>
      </div>
    </div>
  );
}
