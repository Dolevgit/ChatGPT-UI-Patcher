"""Optional sidebar and navigation repairs resolved from native syntax contracts."""
import re
import hashlib
from collections import Counter
from selector_patch import parser, nodes, bindings, literal, factory_entry, containing_factory, exported_factory_entry, UnsupportedPatch


def properties(obj):
    result = {}
    for item in obj.named_children:
        if item.type != 'pair': continue
        key = item.child_by_field_name('key')
        value = item.child_by_field_name('value')
        result[literal(key) or key.text.decode()] = value
    return result


def enclosing(node, types):
    while node is not None and node.type not in types: node = node.parent
    return node


def declarations(body):
    return {n.child_by_field_name('name').text.decode(): n.child_by_field_name('value')
            for statement in body.named_children if statement.type in ('lexical_declaration','variable_declaration')
            for n in statement.named_children if n.type == 'variable_declarator' and n.child_by_field_name('name').type == 'identifier'}


def returned_objects(root, source, token):
    seen = set()
    for match in re.finditer(rb'\b' + re.escape(token) + rb'\b', source):
        node = root.descendant_for_byte_range(match.start(), match.end())
        ret = enclosing(node, {'return_statement'})
        if ret is None or ret.start_byte in seen or not ret.named_children: continue
        seen.add(ret.start_byte)
        value = ret.named_children[0]
        if value.type == 'object': yield ret, value


def arrow_params(arrow):
    params = arrow.child_by_field_name('parameters')
    return params.named_children if params is not None else []


def assignment_arrow(root, source, symbol):
    matches = []
    for match in re.finditer(rb'\b' + re.escape(symbol.encode()) + rb'\s*=', source):
        node = enclosing(root.descendant_for_byte_range(match.start(), match.start()+len(symbol)), {'assignment_expression'})
        if node is None or node.child_by_field_name('left').text != symbol.encode(): continue
        value = node.child_by_field_name('right')
        if value.type != 'call_expression': continue
        args = value.child_by_field_name('arguments').named_children
        if len(args) >= 2 and args[1].type == 'arrow_function': matches.append(args[1])
    if len(matches) != 1: raise UnsupportedPatch('Could not locate the native sidebar mode selector', 'hide_gpt_projects')
    return matches[0]


def imported_mode_arrow(arrow, selector):
    """Follow a namespace import to its selector definition in the same chunk."""
    scope = enclosing(arrow, {'method_definition', 'function_expression'})
    if scope is not None and scope.type == 'function_expression':
        scope = scope.parent.parent if scope.parent.type == 'parenthesized_expression' else scope.parent
    _, factory = factory_entry(scope)
    if factory is None:
        raise UnsupportedPatch('Could not locate the sidebar selector factory', 'hide_gpt_projects')
    params = factory.child_by_field_name('parameters').named_children
    namespace = selector.child_by_field_name('object')
    key = selector.child_by_field_name('property').text.decode()
    imported = declarations(factory.child_by_field_name('body')).get(namespace.text.decode())
    if len(params) != 3 or imported is None or imported.type != 'call_expression':
        raise UnsupportedPatch('Could not resolve the sidebar selector import', 'hide_gpt_projects')
    args = imported.child_by_field_name('arguments').named_children
    if imported.child_by_field_name('function').text != params[2].text or len(args) != 1 or not literal(args[0]):
        raise UnsupportedPatch('Unexpected sidebar selector import', 'hide_gpt_projects')
    module = literal(args[0])
    matches = []
    for entry in scope.parent.named_children:
        name, sibling = factory_entry(entry)
        if name is None or (literal(name) or name.text.decode()) != module:
            continue
        params = sibling.child_by_field_name('parameters').named_children
        if len(params) != 3 or sibling.has_error:
            continue
        _, exports, load = params
        body = sibling.child_by_field_name('body')
        values = declarations(body)
        for call in nodes(body):
            if call.type != 'call_expression' or call.child_by_field_name('function').text != load.text + b'.d':
                continue
            args = call.child_by_field_name('arguments').named_children
            if len(args) not in (2, 3) or args[0].text != exports.text:
                continue
            for index, obj in enumerate(args[1:]):
                value = properties(obj).get(key) if obj.type == 'object' else None
                if value is None:
                    continue
                if index == 0 and value.type == 'arrow_function':
                    value = value.child_by_field_name('body')
                if value.type == 'identifier':
                    value = values.get(value.text.decode())
                if value is not None and value.type == 'call_expression':
                    selector_args = value.child_by_field_name('arguments').named_children
                    if len(selector_args) >= 2 and selector_args[1].type == 'arrow_function':
                        matches.append(selector_args[1])
    if len(matches) != 1:
        raise UnsupportedPatch('Could not identify one imported sidebar mode selector', 'hide_gpt_projects')
    return matches[0]


def derived_sidebar_mode(ret):
    """Find the mode key of a sidebar selector backed by a derived signal."""
    callback = enclosing(ret, {'arrow_function'})
    if callback is None or callback.parent.type != 'arguments':
        return None
    call = callback.parent.parent
    callee = call.child_by_field_name('function')
    if callee is None or callee.type != 'member_expression' or callee.child_by_field_name('property').text != b'derived$':
        return None
    outer = enclosing(call.parent, {'arrow_function'})
    params = arrow_params(outer) if outer else []
    if len(params) != 3 or params[1].type != 'identifier' or params[2].type != 'object_pattern' or outer.has_error:
        return None
    if callee.child_by_field_name('object').text != params[0].text or 'get' not in bindings(params[2]):
        return None
    return params[1].text.decode()


def product_switch(fn):
    """Locate the successful native mode change and its router dependencies."""
    params = fn.child_by_field_name('parameters').named_children
    if len(params) != 2 or any(p.type != 'identifier' for p in params):
        return None
    scope, target = (p.text.decode() for p in params)
    body = fn.child_by_field_name('body')
    if fn.has_error or not all(token in body.text for token in (
            b'returnLocation', b'switchToCodex', b'CodexNavClicked')):
        return None
    locals_ = declarations(body)
    transitions = []
    for name, value in locals_.items():
        if value is None or value.type != 'ternary_expression':
            continue
        test = value.child_by_field_name('condition')
        same = value.child_by_field_name('consequence')
        change = value.child_by_field_name('alternative')
        if (test.type != 'binary_expression' or test.child_by_field_name('operator').text != b'==='
                or test.child_by_field_name('right').text.decode() != target
                or same.text != b'Promise.resolve()' or change.type != 'call_expression'):
            continue
        current = test.child_by_field_name('left').text.decode()
        args = change.child_by_field_name('arguments').named_children
        if current in locals_ and len(args) == 2 and args[0].text.decode() == scope and literal(
                args[1].child_by_field_name('condition').child_by_field_name('left')
                if args[1].type == 'ternary_expression' and args[1].child_by_field_name('condition').type == 'binary_expression'
                else None) == 'work':
            transitions.append((name, current))
    routers = set()
    locations = set()
    for node in nodes(body):
        if node.type == 'if_statement':
            condition = node.child_by_field_name('condition')
            if any(n.type == 'member_expression' and n.child_by_field_name('property').text == b'pathname'
                   for n in nodes(condition)) and b'returnLocation' in node.text:
                for n in nodes(condition):
                    if n.type == 'member_expression' and n.child_by_field_name('property').text == b'pathname':
                        name = n.child_by_field_name('object').text.decode()
                        value = locals_.get(name)
                        if value is not None and value.type == 'call_expression' and value.text.startswith(f'{scope}.get('.encode()):
                            locations.add((name, value.text.decode()))
        if node.type != 'call_expression':
            continue
        call = node.child_by_field_name('function')
        if call.type != 'member_expression' or call.child_by_field_name('property').text != b'navigate':
            continue
        args = node.child_by_field_name('arguments').named_children
        if len(args) == 2 and args[0].type == 'ternary_expression' and literal(args[0].child_by_field_name('consequence')) == '/':
            router = call.text.decode()
            if router.startswith(f'{scope}.get('):
                routers.add(router)
    identities = {}
    for item in nodes(body):
        if item.type != 'call_expression':
            continue
        call = item.child_by_field_name('function')
        args = item.child_by_field_name('arguments').named_children
        if len(args) == 1 and call.text.endswith(b'.get') and args[0].type == 'member_expression':
            key = args[0].child_by_field_name('property').text.decode()
            if key in ('chatGptAuthenticatedUserId$', 'chatGptAuthenticatedAccountId$'):
                identities.setdefault(key, set()).add(args[0].text.decode())
    if (len(transitions) != 1 or len(routers) != 1 or len(locations) != 1
            or len(identities) != 2 or any(len(values) != 1 for values in identities.values())):
        return None
    promise, current = transitions[0]
    location, read_location = next(iter(locations))
    navigate = next(iter(routers))
    account = next(iter(identities['chatGptAuthenticatedAccountId$']))
    user = next(iter(identities['chatGptAuthenticatedUserId$']))
    statement = next(n.parent for n in nodes(body) if n.type == 'variable_declarator'
                     and n.child_by_field_name('name').text.decode() == promise and n.parent.parent == body)
    return statement, f'''
if({current}!=={target} && {read_location}==={location}){{
  const account={scope}.get({account}),user={scope}.get({user});
  if(account!=null && user!=null){{
    let history=__customProductLocations.get({scope});
    if(history?.account!==account || history?.user!==user){{
      history={{account,user,locations:new Map()}};
      __customProductLocations.set({scope},history);
    }}
    if({location}?.pathname && !/^\\/library(?:\\/|$)/.test({location}.pathname)){{
      history.locations.set({current},{location});
    }}
    const ticket=history.ticket={{}};
    {promise}.then(()=>{{
      if(history.ticket!==ticket || {scope}.get({account})!==account || {scope}.get({user})!==user
          || {read_location}!=={location})return;
      const saved=history.locations.get({target});
      {navigate}(saved ? saved.pathname+(saved.search??"")+(saved.hash??"") : "/",{{state:saved?.state}});
    }},()=>{{}});
  }}
}}
'''


def discover(source, options):
    """Return edits and the individual contracts satisfied in this UI bundle."""
    root = parser().parse(source).root_node
    edits = []
    found = Counter()
    def edit(node, replacement, feature):
        edits.append({'start': node.start_byte, 'end': node.end_byte, 'replacement': replacement, 'feature': feature})
    def insert(offset, replacement, feature):
        edits.append({'start': offset, 'end': offset, 'replacement': replacement, 'feature': feature})

    if options['separate_recents'] and b'linkedChatGptProjectIdByLocalProjectId' in source:
        for ret, obj in returned_objects(root, source, b'flatConversationHistory'):
            props = properties(obj)
            if not {'source', 'mode', 'workVisibility', 'includeChatGptProjects', 'loadHistory',
                    'linkedChatGptProjectIdByLocalProjectId', 'conversationFilter', 'flatConversationHistory'} <= props.keys():
                continue
            mode = derived_sidebar_mode(ret)
            source_value = props['source']
            filters = props['conversationFilter']
            if mode is None or source_value.type != filters.type or source_value.type != 'identifier':
                continue
            native_source = source_value.text.decode()
            native_filter = filters.text.decode()
            product = f'({mode}==="codex"?"codex":{mode}==="chatgpt"?"chatgpt":{native_source})'
            edit(source_value, f'{native_source}==="all"?{product}:{native_source}', 'separate_recents')
            edit(filters, f'{mode}==="codex"?"tasks":{mode}==="chatgpt"?"chats":{native_filter}', 'separate_recents')
            found['projected_source_filter'] += 1

    if options['hide_gpt_projects'] and b'showProjectsInRecents' in source:
        for ret, obj in returned_objects(root, source, b'showProjectSection'):
            props = properties(obj)
            if set(props) != {'grouping', 'mode', 'showProjectSection', 'showProjectsInRecents'}:
                continue
            mode = derived_sidebar_mode(ret)
            if mode is None:
                continue
            insert(ret.start_byte, f'if({mode}==="chatgpt")return {{grouping:"list",mode:"list",showProjectSection:false,showProjectsInRecents:true}};', 'hide_gpt_projects')
            found['project_projection'] += 1

    if options['hide_gpt_projects'] or options['separate_recents']:
        for ret, obj in returned_objects(root, source, b'conversationFilter'):
            props = properties(obj)
            if not {'source','mode','conversationFilter','flatConversationHistory','linkedProjectsOnly'} <= props.keys(): continue
            if not {'workLocalSidebarContentVisible', 'workVisibility'} & props.keys(): continue
            arrow = enclosing(ret, {'arrow_function'})
            params = arrow_params(arrow) if arrow else []
            if len(params) != 2 or params[0].type != 'identifier' or params[1].type != 'object_pattern': continue
            if arrow.has_error: continue
            mode = params[0].text.decode()
            get = bindings(params[1]).get('get')
            if get is None: continue
            if options['separate_recents']:
                insert(obj.end_byte-1, f',source:{mode}==="codex"?"codex":"chatgpt",conversationFilter:{mode}==="codex"?"tasks":"chats"', 'separate_recents')
                found['source_filter'] += 1
            if options['hide_gpt_projects']:
                flat = props['flatConversationHistory'].text.decode()
                insert(obj.end_byte-1, f',flatConversationHistory:{mode}==="chatgpt"||({flat})', 'hide_gpt_projects')
                value = declarations(arrow.child_by_field_name('body')).get(props['mode'].text.decode())
                if value is None or value.type != 'call_expression' or value.child_by_field_name('function').text.decode() != get:
                    raise UnsupportedPatch('Could not resolve project grouping', 'hide_gpt_projects')
                args = value.child_by_field_name('arguments').named_children
                if len(args) != 2 or args[1].text != params[0].text:
                    raise UnsupportedPatch('Unexpected project grouping contract', 'hide_gpt_projects')
                selector = args[0]
                if selector.type == 'identifier':
                    mode_arrow = assignment_arrow(root, source, selector.text.decode())
                elif selector.type == 'member_expression':
                    mode_arrow = imported_mode_arrow(arrow, selector)
                else:
                    raise UnsupportedPatch('Unexpected project grouping selector', 'hide_gpt_projects')
                mode_params = arrow_params(mode_arrow)
                body = mode_arrow.child_by_field_name('body')
                if not mode_params or mode_params[0].type != 'identifier' or body.type != 'statement_block' or mode_arrow.has_error:
                    raise UnsupportedPatch('Could not customize project grouping', 'hide_gpt_projects')
                insert(body.start_byte+1, f'if({mode_params[0].text.decode()}==="chatgpt")return "list";', 'hide_gpt_projects')
                found['project_mode'] += 1

    if options['separate_recents']:
        for match in re.finditer(b'showSourceFilter',source):
            node=enclosing(root.descendant_for_byte_range(match.start(),match.end()),{'pair'})
            if node is None or node.child_by_field_name('key').text!=b'showSourceFilter':continue
            fn=enclosing(node,{'function_declaration'})
            if fn is not None and b'sidebarElectron.chatGptWork.recents' in fn.text:
                edit(node.child_by_field_name('value'),'false','separate_recents');found['source_filter_ui']+=1

    if options['hide_gpt_projects']:
        recent_functions=set()
        for match in re.finditer(b'sidebarElectron.chatGptWork.recents',source):
            fn=enclosing(root.descendant_for_byte_range(match.start(),match.end()),{'function_declaration'})
            if fn is None or fn.start_byte in recent_functions or fn.has_error:continue
            recent_functions.add(fn.start_byte)
            params=fn.child_by_field_name('parameters').named_children
            body=fn.child_by_field_name('body');mode=None
            if len(params)!=1 or params[0].type!='identifier':continue
            for statement in body.named_children:
                if statement.type not in ('lexical_declaration','variable_declaration'):continue
                for declaration in statement.named_children:
                    if declaration.type!='variable_declarator':continue
                    name=declaration.child_by_field_name('name');value=declaration.child_by_field_name('value')
                    if name.type=='object_pattern' and value is not None and value.text==params[0].text:
                        mode=bindings(name).get('sidebarMode') or mode
            if mode is None:continue
            writers=[];react=set()
            for node in nodes(body):
                if node.type=='member_expression' and node.child_by_field_name('property').text==b'useEffect':
                    obj=node.child_by_field_name('object')
                    if obj.type=='identifier':react.add(obj.text.decode())
                if node.type!='call_expression':continue
                call=node.child_by_field_name('function');args=node.child_by_field_name('arguments').named_children
                if call.type == 'parenthesized_expression':
                    sequence = call.named_children[0]
                    if sequence.type == 'sequence_expression' and len(sequence.named_children) == 2 and sequence.named_children[0].text == b'0':
                        call = sequence.named_children[1]
                if call.type in ('identifier', 'member_expression') and len(args)==3 and literal(args[1])=='chats' and args[0].type=='identifier' and args[2].type=='identifier':
                    writers.append((call.text.decode(),args[0].text.decode()))
            if len(set(writers))!=1 or len(react)!=1:raise UnsupportedPatch('Could not open the native recent-chat section','hide_gpt_projects')
            write,store=writers[0];runtime=next(iter(react))
            statement=next(n for n in body.named_children if n.type in ('lexical_declaration','variable_declaration'))
            initialized = {n.child_by_field_name('name').text.decode() for n in statement.named_children
                           if n.type == 'variable_declarator' and n.child_by_field_name('value') is not None}
            for n in statement.named_children:
                if n.type == 'variable_declarator' and n.child_by_field_name('name').type == 'object_pattern':
                    initialized.update(bindings(n.child_by_field_name('name')).values())
            if not {mode, store} <= initialized:
                raise UnsupportedPatch('Could not locate initialized recent-chat bindings', 'hide_gpt_projects')
            insert(statement.end_byte,f';(0,{runtime}.useEffect)(()=>{{if({mode}==="chatgpt")(0,{write})({store},"chats",false)}},[{mode},{store}]);','hide_gpt_projects')
            found['recent_expansion']+=1

        for ret, obj in returned_objects(root, source, b'chatOrderInput'):
            props = properties(obj)
            if not {'entries','layout','chatOrderInput'} <= props.keys(): continue
            arrow = enclosing(ret, {'arrow_function'})
            params = arrow_params(arrow) if arrow else []
            if len(params) != 2 or params[0].type != 'identifier' or arrow.has_error: continue
            decls = declarations(arrow.child_by_field_name('body'))
            entries = decls.get(props['entries'].text.decode())
            layout = decls.get(props['layout'].text.decode())
            if entries is None or entries.type != 'array' or layout is None or layout.type != 'call_expression': continue
            args = layout.child_by_field_name('arguments').named_children
            if len(args) != 2 or args[0].type != 'array': continue
            mode = params[0].text.decode()+'.sidebarMode'
            for value in [entries,args[0]]:
                edit(value, f'({value.text.decode()}).filter(__customEntry=>{mode}!=="chatgpt"||__customEntry.kind!=="project")', 'hide_gpt_projects')
            insert(obj.end_byte-1,f',...({mode}==="chatgpt"?{{orderedPinnedProjectGroups:[],allCodexProjectGroups:[],codexProjectGroups:[],chatGptProjectTargets:[]}}:{{}})','hide_gpt_projects')
            found['project_layout'] += 1

        seen = set()
        for match in re.finditer(b'sidebarElectron.projectsNavLink',source):
            node = root.descendant_for_byte_range(match.start(),match.end())
            while node is not None:
                if node.type == 'ternary_expression':
                    consequence = node.child_by_field_name('consequence')
                    if consequence is not None and consequence.type == 'object' and b'/projects' in consequence.text and {'id','onSelect','label','isCurrentDestination'} <= properties(consequence).keys():
                        break
                node = node.parent
            if node is None or node.start_byte in seen: continue
            seen.add(node.start_byte)
            fn = enclosing(node,{'function_declaration'})
            if fn is None or fn.has_error: continue
            mode_names=[]
            for name,value in declarations(fn.child_by_field_name('body')).items():
                if value is not None and value.type == 'ternary_expression' and literal(value.child_by_field_name('consequence'))=='chatgpt' and literal(value.child_by_field_name('alternative'))=='codex':
                    mode_names.append(name)
            if len(mode_names)!=1: raise UnsupportedPatch('Could not resolve the Projects navigation mode', 'hide_gpt_projects')
            condition=node.child_by_field_name('condition')
            edit(condition,f'({mode_names[0]}==="codex"&&({condition.text.decode()}))','hide_gpt_projects')
            found['project_navigation']+=1

    if options['bug_fixes']:
        seen=set()
        for match in re.finditer(b'codexLocalAccessStatus',source):
            fn=enclosing(root.descendant_for_byte_range(match.start(),match.end()),{'function_declaration'})
            if fn is None or fn.start_byte in seen: continue
            seen.add(fn.start_byte)
            params=fn.child_by_field_name('parameters').named_children
            if len(params)!=2 or params[1].type!='object_pattern' or fn.has_error: continue
            props=bindings(params[1])
            if not {'currentMode','nextMode','navigate','restoreNavigation','startNewConversation'}<=props.keys():continue
            matches=[]
            for node in nodes(fn.child_by_field_name('body')):
                if node.type!='if_statement':continue
                condition=node.child_by_field_name('condition');body=node.child_by_field_name('consequence')
                if body is None or b'sidebarThreadLocationId' not in body.text:continue
                if not any(n.type=='identifier' and n.text.decode()==props['nextMode'] for n in nodes(condition)):continue
                if not any(literal(n)=='work' for n in nodes(condition)):continue
                matches.append(condition)
            if len(matches)!=1:raise UnsupportedPatch('Could not isolate the route reuse bug','bug_fixes')
            edit(matches[0],'(false)','bug_fixes');found['product_navigation']+=1
            key, _ = containing_factory(fn)
            if key is not None and exported_factory_entry(key.parent)[1] is not None:
                edits[-1]['factory'] = literal(key) or key.text.decode()
        for match in re.finditer(rb'\breturnLocation\b', source):
            node = root.descendant_for_byte_range(match.start(), match.end())
            fn = enclosing(node, {'function_declaration'})
            if fn is None or fn.start_byte in seen:
                continue
            seen.add(fn.start_byte)
            key, factory = containing_factory(fn)
            if key is None or exported_factory_entry(key.parent)[1] is None:
                continue
            result = product_switch(fn)
            if result is None:
                continue
            statement, code = result
            if b'__customProductLocations' in factory.text:
                raise UnsupportedPatch('Could not bind product navigation history', 'bug_fixes')
            insert(fn.start_byte, 'const __customProductLocations=new WeakMap();', 'bug_fixes')
            insert(statement.end_byte, ';' + code, 'bug_fixes')
            edits[-1]['factory'] = literal(key) or key.text.decode()
            found['product_navigation'] += 1
    return edits,found


def error_signature(tree):
    result=[];pending=[tree.root_node]
    while pending:
        node=pending.pop()
        if node.is_error or node.is_missing:
            result.append((node.type,hashlib.sha256(node.text).hexdigest()))
        elif node.has_error:
            pending.extend(node.named_children)
    return Counter(result)


def apply(source, edits):
    chunks=[];offset=0
    for value in sorted(edits,key=lambda e:(e['start'],e['end'])):
        start,end=value['start'],value['end']
        if start<offset or end<start or end>len(source):raise UnsupportedPatch('Overlapping UI changes')
        chunks.extend([source[offset:start],value['replacement'].encode()]);offset=end
    chunks.append(source[offset:]);result=b''.join(chunks)
    p=parser()
    if error_signature(p.parse(source))!=error_signature(p.parse(result)):
        raise UnsupportedPatch('The modified UI did not pass its syntax check')
    return result
