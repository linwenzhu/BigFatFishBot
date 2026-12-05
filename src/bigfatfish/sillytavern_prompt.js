async ({ card, history, input, structured, data, note, maxTokens, maxContext }) => {
    const app = await import('/script.js');
    const api = await import('/scripts/openai.js');
    const wi = await import('/scripts/world-info.js');
    const { power_user } = await import('/scripts/power-user.js');
    const char = { ...card, avatar: 'bff-transient.png', data: card };
    app.characters.push(char);
    app.setCharacterId(app.characters.length - 1);
    app.setCharacterName(card.name);
    power_user.prefer_character_prompt = true;
    power_user.prefer_character_jailbreak = true;
    api.oai_settings.openai_max_context = maxContext;
    api.oai_settings.openai_max_tokens = maxTokens;
    api.oai_settings.chat_completion_source = 'custom';
    // Fixed compilation hint for reproducibility. Tokenizer POSTs are intercepted locally.
    // Credentials, model identity and provider request settings belong to Core.
    api.oai_settings.custom_model = 'deepseek-flash';
    api.oai_settings.function_calling = false;
    api.oai_settings.personality_format = '';
    api.oai_settings.scenario_format = '';
    app.setOnlineStatus("bff-local");

    app.chat.splice(0);
    for (const [, user, reply] of history) {
        app.chat.push({ name: app.name1, is_user: true, mes: user, extra: {} });
        app.chat.push({
            name: card.name, is_user: false,
            mes: structured ? JSON.stringify({ reply }) : reply, extra: {},
        });
    }
    app.chat.push({ name: app.name1, is_user: true, mes: input, extra: {} });

    const fields = app.getCharacterCardFields();
    const manager = api.setupChatCompletionPromptManager(api.oai_settings);
    manager.handleCharacterSelected({ detail: { id: app.this_chid } });
    manager.sanitizeServiceSettings();
    const required = ['chatHistory', 'charDescription', 'charPersonality',
        'scenario', 'dialogueExamples', 'main', 'jailbreak', 'authorsNote'];
    const order = manager.getPromptOrderForCharacter(manager.activeCharacter);
    for (const key of required) {
        const entry = order.find(row => row.identifier === key);
        if (entry) entry.enabled = true;
        else order.push({ identifier: key, enabled: true });
    }
    wi.setWorldInfoSettings({
        world_info: [], world_info_recursive: false, world_info_match_whole_words: false,
        world_info_depth: 3, world_info_budget: 12, world_info_budget_cap: 1200,
    }, { world_names: [] });
    const lore = await wi.getWorldInfoPrompt(
        app.chat.map(turn => turn.mes).reverse(), maxContext, true, {},
    );
    const examples = card.mes_example
        .replaceAll('{{user}}:', () => app.name1 + ':')
        .replaceAll('{{char}}:', () => app.name2 + ':');
    const [messages] = await api.prepareOpenAIMessages({
        name2: app.name2,
        charDescription: fields.description,
        charPersonality: fields.personality,
        scenario: fields.scenario,
        worldInfoBefore: lore.worldInfoBefore,
        worldInfoAfter: lore.worldInfoAfter,
        extensionPrompts: note ? { '2_floating_prompt': { value: note, position: 0, role: 0 } } : {},
        type: 'normal',
        systemPromptOverride: fields.system,
        jailbreakPromptOverride: fields.jailbreak,
        messages: api.setOpenAIMessages(app.chat),
        messageExamples: api.setOpenAIMessageExamples(app.parseMesExamples(examples, false)),
    }, false);
    if (manager.error || !messages.some(message => message.role === 'user')) {
        throw new Error('Native Prompt Manager did not retain the current turn');
    }
    const result = messages.map(({ role, content, name }) => name ? { role, content, name } : { role, content });
    // The privacy-scoped data is appended after macro expansion, before the actual current user turn.
    const cursor = result.findLastIndex(row => row.role === 'user');
    if (cursor === -1 || !result[cursor].content.includes(input.replaceAll("\r", ""))) {
        throw new Error('Current user message was not preserved by the native compositor');
    }
    if (data) result.splice(cursor, 0, { role: 'user', content: data });
    return result;
}
