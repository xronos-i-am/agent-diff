// Всплывающее уведомление в правом нижнем углу экрана.
export function Toast({message}: {message: string | null}) {
  return (
    <div id="toast" style={{display: message ? 'block' : 'none'}}>
      {message ?? ''}
    </div>
  );
}
