// SPDX-License-Identifier: MIT
// Copyright (c) 2026 Vitor Alberto Boarreto
// Provided "AS IS", without warranty of any kind. See LICENSE.
//
// O painel é um HTML só, com o JavaScript inline. Um parêntese a mais quebra a página
// inteira e nenhum teste Python percebe: este script compila cada <script> e falha se
// algum tiver erro de sintaxe. Também confere os idiomas: todo texto de tr("...") e
// tr`...`, e todo texto fixo do HTML, precisa de tradução em EN, e EN não pode ter sobras.
// Uso: node scripts/check_panel.mjs [arquivo]
import { readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";

const file = process.argv[2]
  ? pathToFileURL(process.argv[2])
  : new URL("../src/repromend/daemon/ui/index.html", import.meta.url);
const html = readFileSync(file, "utf8").replace(/\r\n/g, "\n");
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map((m) => m[1]);

if (scripts.length === 0) {
  console.error("Nenhum <script> encontrado no painel.");
  process.exit(1);
}
for (const [index, code] of scripts.entries()) {
  try {
    new Function(code);
  } catch (error) {
    console.error(`Erro de sintaxe no <script> ${index + 1} do painel: ${error.message}`);
    process.exit(1);
  }
}

// ---------- Idiomas ----------

const code = scripts.join("\n");
const problems = [];

function dictionary(name) {
  const body = code.match(new RegExp(`const ${name} = (\\{\\n[\\s\\S]*?\\n    \\});`));
  if (!body) {
    console.error(`Não achei o objeto ${name} no painel.`);
    process.exit(1);
  }
  const keys = [...body[1].matchAll(/^ {6}("(?:[^"\\]|\\.)*"):/gm)].map((m) => JSON.parse(m[1]));
  for (const key of keys.filter((k, i) => keys.indexOf(k) !== i)) {
    problems.push(`${name} tem a mesma chave duas vezes: ${JSON.stringify(key)}`);
  }
  return new Function(`return ${body[1]}`)();
}

// Lê o template que começa em `start` (logo depois da crase): devolve a chave, com {0}, {1}...
function templateKey(start) {
  let key = "", index = 0, i = start;
  while (code[i] !== "`") {
    if (code[i] === "\\") {
      key += code.slice(i, i + 2);
      i += 2;
    } else if (code.startsWith("${", i)) {
      key += `{${index++}}`;
      i = skipExpression(i + 2);
    } else key += code[i++];
  }
  return { key: new Function(`return \`${key}\``)(), end: i + 1 };
}

function skipExpression(i) {
  for (let depth = 1; ; i++) {
    if (code[i] === "{") depth++;
    else if (code[i] === "}" && --depth === 0) return i + 1;
    else if (code[i] === "`") i = templateKey(i + 1).end - 1;
    else if (code[i] === '"' || code[i] === "'") {
      const quote = code[i];
      for (i++; code[i] !== quote; i++) if (code[i] === "\\") i++;
    }
  }
}

const EN = dictionary("EN");
const EN_DAEMON = dictionary("EN_DAEMON");
const used = new Set();
const inComment = (at) =>
  code.slice(code.lastIndexOf("\n", at) + 1, at).trimStart().startsWith("//");
for (const match of code.matchAll(/\btr\(("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')\)/g)) {
  if (!inComment(match.index)) used.add(new Function(`return ${match[1]}`)());
}
for (const match of code.matchAll(/\btr`/g)) {
  if (!inComment(match.index)) used.add(templateKey(match.index + 3).key);
}
// Texto com acento fora de tr() ficaria em português no painel em inglês. Comparações com
// valores que vêm do daemon (=== "padrão") não são texto de tela.
const afterTables = code.slice(code.indexOf("const LANG_KEY")).replace(/\btr\("[^"\n]*"\)/g, "tr()");
for (const match of afterTables.matchAll(/([!=]== )?("[^"\n`]*[À-ÖØ-öø-ÿ][^"\n`]*")/g)) {
  const line = afterTables.slice(afterTables.lastIndexOf("\n", match.index) + 1, match.index);
  if (!match[1] && !line.includes("//")) problems.push(`Texto fora de tr(): ${match[2]}`);
}
for (const match of afterTables.matchAll(/(tr)?`([^`\n]*[À-ÖØ-öø-ÿ][^`\n]*)`/g)) {
  const line = afterTables.slice(afterTables.lastIndexOf("\n", match.index) + 1, match.index);
  if (!match[1] && !line.includes("//") && !/^[\s)\]},;]/.test(match[2])) {
    problems.push(`Texto fora de tr: ${match[2]}`);
  }
}
const page = html.replace(/<(script|style)>[\s\S]*?<\/\1>/g, "").replace(/<!--[\s\S]*?-->/g, "");
const fixed = [
  ...[...page.matchAll(/>([^<]+)</g)].map((m) => m[1].trim()),
  ...[...page.matchAll(/\s(?:aria-label|title|placeholder)="([^"]+)"/g)].map((m) => m[1]),
];
// Nomes próprios, siglas e a primeira fala do robô, iguais nos dois idiomas.
const SAME = new Set(["ReproMend", "Daemon", "PT", "EN", "Português", "English", "find bugs"]);
for (const text of fixed) {
  if (/\p{L}{2}/u.test(text) && !SAME.has(text) && !/^v\d+\.\d+\.\d+$/.test(text)) used.add(text);
}

const placeholders = (text) => (text.match(/\{\d\}/g) || []).sort().join();
for (const text of used) {
  if (!Object.hasOwn(EN, text)) problems.push(`Sem tradução em EN: ${JSON.stringify(text)}`);
}
for (const text of Object.keys(EN)) {
  if (!used.has(text)) problems.push(`Tradução sem uso em EN: ${JSON.stringify(text)}`);
}
for (const [text, english] of [...Object.entries(EN), ...Object.entries(EN_DAEMON)]) {
  if (!english.trim()) problems.push(`Tradução vazia: ${JSON.stringify(text)}`);
  if (placeholders(text) !== placeholders(english)) {
    problems.push(`Marcadores {n} diferentes na tradução de ${JSON.stringify(text)}`);
  }
}
if (problems.length) {
  console.error(problems.join("\n"));
  process.exit(1);
}
console.log(
  `Painel: ${scripts.length} <script> sem erro de sintaxe, ${used.size} textos em dois idiomas.`,
);
