const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const root = process.argv[2];
const load = createRequire(path.join(root, 'package.json'));
const ts = load('typescript');
const sourceRoot = path.join(root, 'frontend/src');
const routes = [];
const menu = [];

function parse(filename) {
  if (!filename || !fs.existsSync(filename) || !fs.statSync(filename).isFile()) return null;
  const resolved = fs.realpathSync(filename);
  if (!resolved.startsWith(sourceRoot + path.sep)) return null;
  return ts.createSourceFile(filename, fs.readFileSync(resolved, 'utf8'), ts.ScriptTarget.Latest, true);
}

function walk(node, visit) {
  visit(node);
  ts.forEachChild(node, child => walk(child, visit));
}

function unwrap(node) {
  while (node && (ts.isAsExpression(node) || ts.isSatisfiesExpression(node) || ts.isParenthesizedExpression(node))) {
    node = node.expression;
  }
  return node;
}

function properties(node) {
  if (!node || !ts.isObjectLiteralExpression(node)) return {};
  return Object.fromEntries(node.properties.filter(ts.isPropertyAssignment)
    .map(property => [property.name.text, unwrap(property.initializer)]));
}

function string(node) {
  return node && ts.isStringLiteralLike(node) ? node.text : undefined;
}

function menuEntries(list) {
  if (!list || !ts.isArrayLiteralExpression(list)) return;
  for (const element of list.elements) {
    const record = properties(unwrap(element));
    const id = string(record.id);
    if (id && record.routeId) menu.push({
      id, route_id: string(record.routeId),
      params: Object.keys(properties(record.params)),
    });
    menuEntries(record.children);
  }
}

function importedComponent(file, name) {
  for (const statement of file.statements.filter(ts.isImportDeclaration)) {
    const clause = statement.importClause;
    const binding = clause?.namedBindings;
    const specifier = binding && ts.isNamedImports(binding) && binding.elements.find(element => element.name.text === name);
    if (!specifier && clause?.name?.text !== name) continue;
    const relative = string(statement.moduleSpecifier);
    if (!relative?.startsWith('.')) continue;
    const base = path.resolve(path.dirname(file.fileName), relative).replace(/\.[cm]?jsx?$/, '');
    return { name: specifier ? (specifier.propertyName ?? specifier.name).text : 'default',
      file: [base, base + '.tsx', base + '.ts', path.join(base, 'index.tsx'), path.join(base, 'index.ts')]
        .map(parse).find(Boolean) };
  }
  return { file, name };
}

function requiredParams(file, component) {
  const located = importedComponent(file, component);
  if (!located.file) return [];
  const names = new Set();
  for (const statement of located.file.statements) {
    const declarations = ts.isVariableStatement(statement) ? statement.declarationList.declarations : [statement];
    for (const declaration of declarations) {
      const isDefault = declaration.modifiers?.some(modifier => modifier.kind === ts.SyntaxKind.DefaultKeyword);
      if (located.name === 'default' ? !isDefault : declaration.name?.text !== located.name) continue;
      walk(declaration, node => {
        if (!ts.isCallExpression(node) || !['useParams', 'ReactRouter.useParams'].includes(node.expression.getText(located.file))) return;
        const type = node.typeArguments?.[0];
        if (!type || !ts.isTypeLiteralNode(type)) return;
        for (const property of type.members) {
          if (ts.isPropertySignature(property) && !property.questionToken && property.name?.text) names.add(property.name.text);
        }
      });
    }
  }
  return [...names].sort();
}

function add(file, id, destination, component, kind, modes = []) {
  if (!destination?.startsWith('/') || destination === '/*') return;
  routes.push({ id, path: destination, component, kind, frame_modes: modes,
    required_params: component ? requiredParams(file, component) : [],
    file: path.relative(root, file.fileName).split(path.sep).join('/') });
}

const files = ['navigation.ts', 'navigation.tsx', 'application.tsx', 'App.tsx', 'public-routes.tsx', 'frame-routing.tsx'].map(name =>
  parse(path.join(sourceRoot, name))).filter(Boolean);
const registryUsed = files.some(file => !/navigation\.tsx?$/.test(file.fileName) &&
  /\bappRoutes\s*\.\s*(?:map|filter)\s*\(/.test(file.text));
const menuUsed = files.some(file => !/navigation\.tsx?$/.test(file.fileName) &&
  /\bappMenu\b/.test(file.text));
for (const file of files) {
  walk(file, node => {
    if (ts.isVariableDeclaration(node) && node.name.getText(file) === 'menuTargets') {
      for (const [id, target] of Object.entries(properties(unwrap(node.initializer)))) {
        const record = properties(target);
        if (record.routeId) menu.push({id, route_id:string(record.routeId), mode:string(record.mode),
          params:Object.keys(properties(record.params))});
      }
    }
    if (menuUsed && ts.isVariableDeclaration(node) && node.name.getText(file) === 'appMenu') {
      menuEntries(unwrap(node.initializer));
    }
    if (ts.isVariableDeclaration(node) && ['appRoutes', 'publicRoutes'].includes(node.name.getText(file))) {
      const name = node.name.getText(file);
      const list = unwrap(node.initializer);
      if (!list || !ts.isArrayLiteralExpression(list) || (name === 'appRoutes' && !registryUsed)) return;
      for (const element of list.elements) {
        const record = properties(unwrap(element));
        const component = record.component && ts.isIdentifier(record.component) ? record.component.text : undefined;
        const modes = record.frameModes && ts.isArrayLiteralExpression(record.frameModes)
          ? record.frameModes.elements.map(string).filter(Boolean) : [];
        add(file, string(record.id), string(record.path), component, name === 'appRoutes' ? 'registry' : 'public', modes);
      }
    }
    if (!ts.isJsxSelfClosingElement(node) && !ts.isJsxOpeningElement(node)) return;
    if (node.tagName.getText(file).split('.').at(-1) !== 'Route') return;
    const attributes = Object.fromEntries(node.attributes.properties.filter(ts.isJsxAttribute)
      .map(attribute => [attribute.name.getText(file), attribute.initializer]));
    const destination = string(attributes.path) ?? string(attributes.path?.expression);
    const element = attributes.element?.expression;
    const component = element && ts.isJsxSelfClosingElement(element) && ts.isIdentifier(element.tagName)
      ? element.tagName.text : undefined;
    add(file, null, destination, component, 'jsx');
  });
}
process.stdout.write(JSON.stringify({ routes, menu }));
