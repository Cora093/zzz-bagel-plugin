// 仅供本地模块注册。路线文件中的 extensions 始终作为普通数据处理。
const slots = new Map(['trial', 'chains', 'layers', 'pack'].map(name => [name, new Set()]));

export function register(name, handler) {
  const handlers = slots.get(name);
  if (!handlers || typeof handler !== 'function') throw new TypeError('无效的编辑器扩展');
  handlers.add(handler);
  return () => handlers.delete(handler);
}

function emit(name, context) {
  for (const handler of slots.get(name)) handler(context);
}

export { emit };
