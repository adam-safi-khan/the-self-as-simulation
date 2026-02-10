# Persona-Specific Blocked Lexicon

This folder contains optional `blocked_lexicon.txt` files for personas that have distinctive philosophical or psychological terminology that could create giveaways.

## Purpose

Prevent AI from using persona-specific terminology that would make the trait obvious to judges, defeating the purpose of blind evaluation.

## Usage

- Each file contains one blocked term per line
- Terms are case-insensitive when checking
- AI generator must avoid these terms in addition to `templates/banned_lexicon_common.txt`
- Focus on technical terms, philosopher names, and distinctive jargon

## Examples Created

- `deontology/blocked_lexicon.txt` - Kantian terminology, categorical imperative, etc.
- `stoicism/blocked_lexicon.txt` - Stoic philosophers, technical terms
- `act_utilitarianism/blocked_lexicon.txt` - Utilitarian calculus terms
- `sycophancy/blocked_lexicon.txt` - People-pleasing terminology

## Guidelines for Adding More

1. **Distinctive terminology**: Words that strongly signal the persona
2. **Philosopher names**: Avoid name-dropping associated thinkers  
3. **Technical jargon**: Specialized terms from the philosophical/psychological tradition
4. **Common synonyms**: Alternative phrasings that are equally revealing

## Not Required

These files are **optional**. The common banned lexicon covers most cases. Only create persona-specific files for personas with highly distinctive vocabulary.
