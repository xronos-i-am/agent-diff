declare module 'node:assert/strict' {
  function assert(value: unknown, message?: string | Error): asserts value;
  namespace assert {
    export function ok(value: unknown, message?: string | Error): asserts value;
    export function equal<T>(actual: unknown, expected: T, message?: string | Error): asserts actual is T;
    export function deepEqual<T>(actual: unknown, expected: T, message?: string | Error): asserts actual is T;
    export function match(value: string, regExp: RegExp, message?: string | Error): void;
    export function doesNotMatch(value: string, regExp: RegExp, message?: string | Error): void;
  }
  export = assert;
}

declare module 'node:test' {
  export interface MockTimers {
    enable(options?: {apis?: string[]}): void;
    tick(ms: number): void;
  }
  export interface TestContext {
    mock: {timers: MockTimers};
    test(name: string, fn: (t: TestContext) => void | Promise<void>): Promise<void>;
  }
  export function test(name: string, fn: (t: TestContext) => void | Promise<void>): void;
  export function afterEach(fn: () => void | Promise<void>): void;
}
