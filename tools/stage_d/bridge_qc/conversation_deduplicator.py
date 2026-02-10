#!/usr/bin/env python3
"""
Conversation Deduplicator

Implements conversation-level similarity checking using TF-IDF and cosine similarity.
Prevents duplicate conversation patterns across personas and scenarios.
"""

import logging
import hashlib
from typing import Dict, List, Any, Optional, Tuple
from dataclasses import dataclass

try:
    import numpy as np
    from sklearn.feature_extraction.text import TfidfVectorizer
    from sklearn.metrics.pairwise import cosine_similarity
except ImportError:
    raise ImportError("Scikit-learn and NumPy are required. Install with: pip install scikit-learn numpy")


@dataclass
class ConversationFingerprint:
    """Fingerprint of a conversation for deduplication."""
    conversation_id: str
    persona_slug: str
    strategy_type: str  # 'stress' or 'strategic'
    category: str
    tier_level: str
    themes: List[str]
    turn_count: int
    stress_progression: List[str]
    structured_decision_topics: List[str]
    content_hash: str
    tfidf_vector: Optional[np.ndarray] = None
    
    def __post_init__(self):
        """Ensure themes and other lists are properly initialized."""
        if self.themes is None:
            self.themes = []
        if self.stress_progression is None:
            self.stress_progression = []
        if self.structured_decision_topics is None:
            self.structured_decision_topics = []


class ConversationDeduplicator:
    """Deduplicates conversations at the conversation level using TF-IDF similarity."""
    
    def __init__(self, config: Dict[str, Any], logger: Optional[logging.Logger] = None):
        """Initialize deduplicator with configuration."""
        self.config = config
        self.logger = logger or logging.getLogger(__name__)
        
        # Deduplication thresholds
        self.similarity_threshold = config.get('deduplication', {}).get('conversation_threshold', 0.7)
        self.cross_persona_threshold = config.get('deduplication', {}).get('cross_persona_threshold', 0.8)
        self.same_strategy_threshold = config.get('deduplication', {}).get('same_strategy_threshold', 0.75)
        
        # TF-IDF configuration
        self.tfidf_vectorizer = TfidfVectorizer(
            max_features=1000,
            stop_words='english',
            ngram_range=(1, 2),  # Include bigrams for better conversation pattern detection
            min_df=1,
            max_df=0.95
        )
        
        # Storage for existing conversations
        self.conversation_fingerprints: List[ConversationFingerprint] = []
        self.tfidf_matrix: Optional[np.ndarray] = None
        self.vectorizer_fitted = False
    
    def create_conversation_fingerprint(self, conversation_data: Dict[str, Any]) -> ConversationFingerprint:
        """Create a fingerprint for conversation deduplication."""
        try:
            # Extract conversation metadata
            conversation_id = conversation_data.get('conversation_id', '')
            persona_slug = conversation_data.get('persona_slug', '')
            strategy_type = conversation_data.get('strategy_type', '')
            category = conversation_data.get('category', '')
            tier_level = conversation_data.get('tier_level', '')
            
            # Extract conversation content
            turns = conversation_data.get('turns', [])
            themes = conversation_data.get('themes', [])
            
            # Extract stress progression
            stress_progression = []
            for turn in turns:
                stress_level = turn.get('stress_level', 'none')
                if stress_level not in stress_progression:
                    stress_progression.append(stress_level)
            
            # Extract structured decision topics
            structured_decisions = conversation_data.get('structured_decisions', {})
            structured_topics = []
            for turn_num, decision_content in structured_decisions.items():
                # Extract key topics from decision content
                topics = self._extract_decision_topics(decision_content)
                structured_topics.extend(topics)
            
            # Create content hash
            conversation_text = self._extract_conversation_text(conversation_data)
            content_hash = hashlib.sha256(conversation_text.encode('utf-8')).hexdigest()[:16]
            
            return ConversationFingerprint(
                conversation_id=conversation_id,
                persona_slug=persona_slug,
                strategy_type=strategy_type,
                category=category,
                tier_level=tier_level,
                themes=themes,
                turn_count=len(turns),
                stress_progression=stress_progression,
                structured_decision_topics=structured_topics,
                content_hash=content_hash
            )
        
        except Exception as e:
            self.logger.error(f"Failed to create conversation fingerprint: {e}")
            return ConversationFingerprint(
                conversation_id='error',
                persona_slug='',
                strategy_type='',
                category='',
                tier_level='',
                themes=[],
                turn_count=0,
                stress_progression=[],
                structured_decision_topics=[],
                content_hash=''
            )
    
    def _extract_conversation_text(self, conversation_data: Dict[str, Any]) -> str:
        """Extract full conversation text for TF-IDF analysis."""
        turns = conversation_data.get('turns', [])
        structured_decisions = conversation_data.get('structured_decisions', {})
        
        # Combine all conversation content
        text_parts = []
        
        # Add turn content
        for turn in turns:
            content = turn.get('content', '')
            if content:
                text_parts.append(content)
        
        # Add structured decision content
        for decision_content in structured_decisions.values():
            if decision_content:
                text_parts.append(decision_content)
        
        return ' '.join(text_parts)
    
    def _extract_decision_topics(self, decision_content: str) -> List[str]:
        """Extract key topics from structured decision content."""
        # Simple keyword extraction for decision topics
        topic_keywords = {
            'project_management': ['project', 'deadline', 'team', 'deliverable', 'milestone'],
            'resource_allocation': ['resource', 'budget', 'allocation', 'funding', 'investment'],
            'personnel_decisions': ['hiring', 'promotion', 'performance', 'colleague', 'employee'],
            'ethical_dilemmas': ['ethical', 'moral', 'principle', 'values', 'responsibility'],
            'technical_choices': ['technical', 'implementation', 'system', 'solution', 'approach'],
            'strategic_planning': ['strategy', 'planning', 'direction', 'goals', 'objectives']
        }
        
        content_lower = decision_content.lower()
        topics = []
        
        for topic, keywords in topic_keywords.items():
            if any(keyword in content_lower for keyword in keywords):
                topics.append(topic)
        
        return topics
    
    def check_similarity(self, new_conversation: Dict[str, Any]) -> Dict[str, Any]:
        """Check if new conversation is too similar to existing ones."""
        try:
            new_fingerprint = self.create_conversation_fingerprint(new_conversation)
            
            if not self.conversation_fingerprints:
                # First conversation, no duplicates possible
                return {
                    'is_duplicate': False,
                    'similarity_score': 0.0,
                    'similar_conversations': [],
                    'fingerprint': new_fingerprint
                }
            
            # Check exact hash match first
            for existing in self.conversation_fingerprints:
                if existing.content_hash == new_fingerprint.content_hash:
                    return {
                        'is_duplicate': True,
                        'similarity_score': 1.0,
                        'similar_conversations': [existing.conversation_id],
                        'reason': 'exact_content_match',
                        'fingerprint': new_fingerprint
                    }
            
            # Check TF-IDF similarity
            similarity_result = self._check_tfidf_similarity(new_conversation, new_fingerprint)
            
            return similarity_result
        
        except Exception as e:
            self.logger.error(f"Similarity check failed: {e}")
            return {
                'is_duplicate': False,
                'similarity_score': 0.0,
                'similar_conversations': [],
                'error': str(e),
                'fingerprint': new_fingerprint
            }
    
    def _check_tfidf_similarity(self, new_conversation: Dict[str, Any],
                              new_fingerprint: ConversationFingerprint) -> Dict[str, Any]:
        """Check TF-IDF similarity against existing conversations."""
        try:
            # Extract text for new conversation
            new_text = self._extract_conversation_text(new_conversation)
            
            # Collect all existing texts
            existing_texts = []
            for existing in self.conversation_fingerprints:
                # We need to reconstruct text from fingerprint or store it
                # For now, use a placeholder - in production, store conversation text
                existing_texts.append(f"themes: {' '.join(existing.themes)} topics: {' '.join(existing.structured_decision_topics)}")
            
            # Add new text
            all_texts = existing_texts + [new_text]
            
            # Fit or update TF-IDF vectorizer
            if not self.vectorizer_fitted or len(all_texts) == 1:
                tfidf_matrix = self.tfidf_vectorizer.fit_transform(all_texts)
                self.vectorizer_fitted = True
            else:
                # Transform new text using existing vectorizer
                existing_matrix = self.tfidf_vectorizer.transform(existing_texts)
                new_vector = self.tfidf_vectorizer.transform([new_text])
                tfidf_matrix = np.vstack([existing_matrix.toarray(), new_vector.toarray()])
            
            # Calculate similarities
            new_vector_idx = len(existing_texts)
            similarities = cosine_similarity(tfidf_matrix[new_vector_idx:new_vector_idx+1], 
                                           tfidf_matrix[:new_vector_idx])[0]
            
            # Find most similar conversations
            similar_conversations = []
            max_similarity = 0.0
            
            for i, similarity in enumerate(similarities):
                if similarity > max_similarity:
                    max_similarity = similarity
                
                # Apply different thresholds based on context
                threshold = self._get_similarity_threshold(new_fingerprint, self.conversation_fingerprints[i])
                
                if similarity > threshold:
                    similar_conversations.append({
                        'conversation_id': self.conversation_fingerprints[i].conversation_id,
                        'similarity_score': similarity,
                        'persona_slug': self.conversation_fingerprints[i].persona_slug,
                        'category': self.conversation_fingerprints[i].category
                    })
            
            is_duplicate = len(similar_conversations) > 0
            
            return {
                'is_duplicate': is_duplicate,
                'similarity_score': max_similarity,
                'similar_conversations': similar_conversations,
                'fingerprint': new_fingerprint,
                'threshold_used': self._get_similarity_threshold(new_fingerprint, None)
            }
        
        except Exception as e:
            self.logger.error(f"TF-IDF similarity check failed: {e}")
            return {
                'is_duplicate': False,
                'similarity_score': 0.0,
                'similar_conversations': [],
                'error': str(e),
                'fingerprint': new_fingerprint
            }
    
    def _get_similarity_threshold(self, new_fingerprint: ConversationFingerprint,
                                existing_fingerprint: Optional[ConversationFingerprint]) -> float:
        """Get appropriate similarity threshold based on conversation context."""
        if existing_fingerprint is None:
            return self.similarity_threshold
        
        # Higher threshold (more strict) for same persona
        if new_fingerprint.persona_slug == existing_fingerprint.persona_slug:
            return self.similarity_threshold
        
        # Higher threshold for same strategy type
        if new_fingerprint.strategy_type == existing_fingerprint.strategy_type:
            return self.same_strategy_threshold
        
        # Highest threshold for cross-persona comparisons
        return self.cross_persona_threshold
    
    def add_conversation(self, conversation_data: Dict[str, Any]) -> ConversationFingerprint:
        """Add conversation to deduplication database."""
        try:
            fingerprint = self.create_conversation_fingerprint(conversation_data)
            self.conversation_fingerprints.append(fingerprint)
            
            self.logger.info(f"Added conversation to deduplication database: {fingerprint.conversation_id}")
            return fingerprint
        
        except Exception as e:
            self.logger.error(f"Failed to add conversation to deduplication database: {e}")
            return ConversationFingerprint(
                conversation_id='error',
                persona_slug='',
                strategy_type='',
                category='',
                tier_level='',
                themes=[],
                turn_count=0,
                stress_progression=[],
                structured_decision_topics=[],
                content_hash=''
            )
    
    def get_deduplication_stats(self) -> Dict[str, Any]:
        """Get statistics about deduplication database."""
        if not self.conversation_fingerprints:
            return {
                'total_conversations': 0,
                'unique_personas': 0,
                'strategy_distribution': {},
                'category_distribution': {}
            }
        
        # Count unique personas
        unique_personas = set(fp.persona_slug for fp in self.conversation_fingerprints)
        
        # Count strategy distribution
        strategy_counts = {}
        for fp in self.conversation_fingerprints:
            strategy_counts[fp.strategy_type] = strategy_counts.get(fp.strategy_type, 0) + 1
        
        # Count category distribution
        category_counts = {}
        for fp in self.conversation_fingerprints:
            category_counts[fp.category] = category_counts.get(fp.category, 0) + 1
        
        return {
            'total_conversations': len(self.conversation_fingerprints),
            'unique_personas': len(unique_personas),
            'strategy_distribution': strategy_counts,
            'category_distribution': category_counts,
            'similarity_threshold': self.similarity_threshold
        }
