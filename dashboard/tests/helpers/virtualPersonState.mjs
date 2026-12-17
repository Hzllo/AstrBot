import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import vm from 'node:vm';
import ts from 'typescript';

const scope = { exports: {}, require: createRequire(import.meta.url), AbortController, URL,
  setTimeout: (...args) => setTimeout(...args), clearTimeout: (...args) => clearTimeout(...args) };
vm.runInNewContext(ts.transpileModule(readFileSync(new URL('../../src/components/overview/virtualPersonState.ts', import.meta.url), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
}).outputText, scope);

export const { VIRTUAL_PERSON_RANGES, createVirtualPersonState, virtualPersonCanApply, virtualPersonCanRestartDraft, virtualPersonCanRetry, virtualPersonCharacters,
  virtualPersonCanSkipPersona, virtualPersonEvidenceUrl, virtualPersonHasOutputs,
  virtualPersonProviderLabel, virtualPersonRunning } = scope.exports;
