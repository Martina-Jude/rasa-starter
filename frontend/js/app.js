// Global voice-related variables and functions
let recognition = null;
let isListening = false;
let synth = window.speechSynthesis;
let isSpeaking = false;

/**
 * Toggle speech recognition
 */
function toggleSpeechRecognition() {
    if (isListening) {
        recognition.stop();
    } else {
        // Clear any existing text
        document.querySelector('.chat-input textarea').value = '';
        recognition.start();
    }
}

speakTextQueue = [];

/**
 * Speak text using text-to-speech
 * @param {string} text - Text to be spoken
 */
function speakText(text) {
    if (isSpeaking) {
        speakTextQueue.push(text);
        return;
    }

    // Cancel any ongoing speech
    synth.cancel();
    
    // Get checkbox state directly from DOM
    const autoReadCheckbox = document.getElementById('autoReadResponses');
    
    // Only continue if auto-read is enabled
    if (!autoReadCheckbox || !autoReadCheckbox.checked) return;

    isSpeaking = true;
    
    // Clean text of HTML tags
    const cleanText = text.replace(/<[^>]*>?/gm, '');
    
    // Create a new utterance
    const utterance = new SpeechSynthesisUtterance(cleanText);
    
    // Try to get a more natural voice
    let voices = synth.getVoices();
    let preferredVoice = voices.find(voice => 
        voice.name.includes('Samantha') || 
        voice.name.includes('Google') || 
        voice.name.includes('Natural') ||
        (voice.name.includes('US') && voice.name.includes('Female'))
    );
    
    if (preferredVoice) {
        utterance.voice = preferredVoice;
    }
    
    utterance.lang = 'en-US';
    utterance.rate = 0.9; // Slightly slower rate for more natural sound
    utterance.pitch = 1.0;
    utterance.volume = 1.0;
    
    utterance.onstart = () => {
        console.log('Speaking with voice:', utterance.voice ? utterance.voice.name : 'Default voice');
    };
    
    utterance.onend = () => {
        isSpeaking = false;

        if (speakTextQueue.length > 0) {
            const nextText = speakTextQueue.shift();
            speakText(nextText);
        }
    };
    
    utterance.onerror = (event) => {
        console.error('Speech synthesis error', event);
        isSpeaking = false;
    };
    
    // Speak the text
    synth.speak(utterance);
}

// Make the functions available globally
window.toggleSpeechRecognition = toggleSpeechRecognition;
window.speakText = speakText;

document.addEventListener('DOMContentLoaded', () => {
    // Check if required dependencies are loaded
    if (!window.DB) {
        console.error('DB not initialized. Please check db.js is loaded correctly.');
        alert('Application failed to initialize database. Please refresh the page or contact support.');
        return;
    }

    // DOM Elements
    const chatMessages = document.querySelector('.chat-messages');
    const chatInput = document.querySelector('.chat-input textarea');
    const sendButton = document.querySelector('.send-button');
    const micButton = document.querySelector('.mic-button');
    const voiceIndicator = document.querySelector('.voice-indicator');
    const voiceControls = document.querySelector('.voice-controls');
    const clearButton = document.querySelector('.btn-clear');

    // State
    let isTyping = false;
    let conversationContext = {};
    let ready = false;
    let resetting = false;
    let generation = 0;
    let activeRequest = null;
    sendButton.disabled = true;

    // Initialize
    chatInput.focus();
    scrollToBottom();
    initChatbot();

    // Event Listeners
    chatInput.addEventListener('input', autoResizeTextarea);
    chatInput.addEventListener('keydown', handleInputKeydown);
    sendButton.addEventListener('click', sendMessage);
    clearButton.addEventListener('click', clearChat);
    window.sendToRasa = (message) => {
        if (!ready || resetting || activeRequest) return;
        chatInput.value = message;
        sendMessage();
    };

    // Initialize the voices as soon as possible
    function initVoices() {
        return new Promise((resolve) => {
            if (synth.getVoices().length > 0) {
                resolve(synth.getVoices());
                return;
            }
            
            synth.onvoiceschanged = () => {
                resolve(synth.getVoices());
            };
        });
    }
    
    // Initialize voices
    initVoices().then(voices => {
        console.log('Available voices:', voices.map(v => v.name).join(', '));
    });
    
    // Initialize speech recognition if supported
    if ('SpeechRecognition' in window || 'webkitSpeechRecognition' in window) {
        const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
        recognition = new SpeechRecognition();
        recognition.continuous = false;
        recognition.interimResults = true;
        recognition.lang = 'en-US';

        recognition.onstart = () => {
            isListening = true;
            micButton.classList.add('listening');
            voiceIndicator.style.display = 'block';
        };

        recognition.onresult = (event) => {
            const transcript = Array.from(event.results)
                .map(result => result[0])
                .map(result => result.transcript)
                .join('');
            
            chatInput.value = transcript;
            autoResizeTextarea();
        };

        recognition.onend = () => {
            isListening = false;
            micButton.classList.remove('listening');
            voiceIndicator.style.display = 'none';
            
            // If we have content, send after a short delay to allow user to see what was recognized
            if (chatInput.value.trim()) {
                const speechGeneration = generation;
                setTimeout(() => {
                    if (speechGeneration === generation && !resetting) sendMessage();
                }, 1000);
            }
        };

        recognition.onerror = (event) => {
            console.error('Speech recognition error', event.error);
            isListening = false;
            micButton.classList.remove('listening');
            voiceIndicator.style.display = 'none';
        };

        // Add event listener for the mic button
        micButton.addEventListener('click', toggleSpeechRecognition);
        
        // Show voice controls since speech is supported
        if (voiceIndicator) {
            voiceIndicator.style.display = 'flex';
            console.log('Voice controls should be visible');
        }
    } else {
        // Hide mic button if speech recognition is not supported
        if (micButton) micButton.style.display = 'none';
        if (voiceIndicator) voiceIndicator.style.display = 'none';
        console.warn('Speech recognition not supported in this browser');
    }

    /**
     * Initialize Chatbot and its services
     */
    async function initChatbot() {
        try {
            console.log('Initializing Chatbot...');
            const response = await fetch('/api/conversation', {method: 'POST'});
            if (!response.ok) throw new Error('Unable to initialize conversation');
            const state = await response.json();
            if (state.fresh) await window.DB.db.conversations.clear();
            // Load previous messages only for the current browser session.
            const conversations = await loadRecentConversations();
            conversations.forEach((conversation) => {
                addMessageToChat(conversation.sender, conversation.message, Date.parse(conversation.timestamp), false);
            })

            ready = true;
            sendButton.disabled = false;
            console.log('Chatbot initialization complete');
        } catch (error) {
            console.error('Error initializing Chatbot:', error);
        }
    }

    /**
     * Load recent conversations from the database
     */
    async function loadRecentConversations() {
        try {
            const conversations = (await window.DB.getConversations())
                .sort((a, b) => new Date(a.timestamp) - new Date(b.timestamp));

            // Only load the last 10 conversations if there are any
            if (conversations && conversations.length > 0) {
                const recentConversations = conversations.slice(-10);

                // Update context with historical data
                conversationContext.history = recentConversations;
                console.log('Loaded conversation history');
            }

            return conversations;
        } catch (error) {
            console.error('Error loading conversations:', error);
        }
    }

    /**
     * Auto-resize textarea as user types
     */
    function autoResizeTextarea() {
        chatInput.style.height = 'auto';
        chatInput.style.height = chatInput.scrollHeight + 'px';
    }

    /**
     * Handle keydown in the textarea (e.g., Enter to send)
     */
    function handleInputKeydown(e) {
        if (e.key === 'Enter' && !e.shiftKey) {
            e.preventDefault();
            sendMessage();
        }
    }

    /**
     * Send user message and get bot response
     */
    function sendMessage() {
        const message = chatInput.value.trim();
        if (!message || !ready || resetting || activeRequest) return;
        const requestGeneration = generation;
        const controller = new AbortController();
        activeRequest = controller;
        sendButton.disabled = true;

        // Current timestamp
        const timestamp = new Date();

        // Add user message to chat
        addMessageToChat('user', message, timestamp);

        // Save user message to database
        window.DB.saveConversation({
            sender: 'user',
            message: message,
            context: conversationContext,
            timestamp: timestamp.toISOString() // Explicit timestamp
        });

        // Clear input
        chatInput.value = '';
        chatInput.style.height = 'auto';

        // Show typing indicator
        showTypingIndicator();

        // Send message to Python backend and get response
        fetch('/api/send_message', { 
            method: 'POST',
            headers: {
                'Content-Type': 'application/json'
            },
            body: JSON.stringify({ message: message, context: conversationContext }),
            signal: controller.signal
        })
            .then(response => {
                if (!response.ok) {
                    throw new Error(`Server responded with ${response.status}: ${response.statusText}`);
                }
                return response.json();
            })
            .then(data => {
                if (requestGeneration !== generation) return;
                console.log("Response received from Rasa");
                const responseTimestamp = new Date();
                hideTypingIndicator();

                // Check if data is in the expected format
                if (data.fallback_response) {
                    // Handle fallback response (error case)
                    addMessageToChat('bot', data.fallback_response[0].text, responseTimestamp);
                    return;
                }

                // Process Rasa response
                handleRasaResponse(data, responseTimestamp);
            })
            .catch(error => {
                if (requestGeneration !== generation || error.name === 'AbortError') return;
                const errorTimestamp = new Date();
                console.error('Error getting response from Rasa:', error);
                hideTypingIndicator();
                addMessageToChat('bot', 'Sorry, I could not get a response. Please try again later.', errorTimestamp);
            })
            .finally(() => {
                if (requestGeneration !== generation) return;
                activeRequest = null;
                hideTypingIndicator();
                sendButton.disabled = !ready || resetting;
            });
    }

    /**
     * Handle Rasa response and perform actions based on it
     * @param {Object} response - Response from Rasa backend
     * @param {Date} timestamp - Timestamp when response was received
     */
    function handleRasaResponse(response, timestamp) {
        console.log("Processing response");
        
        // Check if response is an array (direct messages)
        if (Array.isArray(response)) {
            response.forEach(message => {
                if (message.text) {
                    addMessageToChat('bot', message.text, timestamp);

                    // Save bot response to database
                    window.DB.saveConversation({
                        sender: 'bot',
                        message: message.text,
                        context: conversationContext,
                        timestamp: timestamp.toISOString()
                    });
                }
            });
            return;
        }
        
        // Handle messages
        if (response.messages && response.messages.length > 0) {
            response.messages.forEach(message => {
                if (message.text) {
                    addMessageToChat('bot', message.text, timestamp);

                    // Save bot response to database
                    window.DB.saveConversation({
                        sender: 'bot',
                        message: message.text,
                        context: response.context || conversationContext,
                        timestamp: timestamp.toISOString()
                    });
                }
            });
        }

        // Process actions from Rasa
        if (response.actions && response.actions.length > 0) {
            response.actions.forEach(action => {
                executeAction(action, response.context);
            });
        }

        // Update conversation context
        if (response.context) {
            conversationContext = {
                ...conversationContext,
                ...response.context
            };
        }
        
        // If no response was processed, show a fallback message
        if ((!response.messages || response.messages.length === 0) && 
            (!response.actions || response.actions.length === 0)) {
            addMessageToChat('bot', "I'm processing your request. Please give me a moment.", timestamp);
        }
    }

    /**
     * Execute actions received from Rasa
     * @param {Object} action - Action to execute
     * @param {Object} context - Context for the action
     */
    function executeAction(action, context) {
        switch (action.name) {
            default:
                console.log('Unknown action:', action.name);
        }
    }

    /**
     * Format timestamp to human-readable string
     * @param {Date} timestamp - The timestamp to format
     * @returns {string} - Formatted timestamp string
     */
    function formatTimestamp(timestamp) {
        // If it's not a Date object, try to convert it
        if (!(timestamp instanceof Date)) {
            timestamp = new Date(timestamp);
        }

        // Check if timestamp is today
        const now = new Date();
        const isToday = timestamp.toDateString() === now.toDateString();

        // Format options
        const timeOptions = { hour: '2-digit', minute: '2-digit' };
        const dateTimeOptions = {
            month: 'short',
            day: 'numeric',
            hour: '2-digit',
            minute: '2-digit'
        };

        // If it's today, just show the time, otherwise show date and time
        return timestamp.toLocaleString(undefined, isToday ? timeOptions : dateTimeOptions);
    }

    /**
     * Add a message to the chat
     */
    function addMessageToChat(sender, text, timestamp = new Date(), newMessage = true) {
        const messageDiv = document.createElement('div');
        messageDiv.classList.add('message');
        messageDiv.classList.add(sender === 'user' ? 'user-message' : 'bot-message');

        const avatarDiv = document.createElement('div');
        avatarDiv.classList.add('message-avatar');

        const avatarIcon = document.createElement('i');
        avatarIcon.classList.add('fa-solid');
        avatarIcon.classList.add(sender === 'user' ? 'fa-user' : 'fa-robot');

        avatarDiv.appendChild(avatarIcon);
        messageDiv.appendChild(avatarDiv);

        const contentDiv = document.createElement('div');
        contentDiv.classList.add('message-content');

        const textDiv = document.createElement('div');
        textDiv.classList.add('message-text');

        // Treat user and bot messages as text, never executable HTML.
        textDiv.textContent = text;
        textDiv.style.whiteSpace = 'pre-wrap';

        const timeDiv = document.createElement('div');
        timeDiv.classList.add('message-time');
        timeDiv.textContent = formatTimestamp(timestamp);

        contentDiv.appendChild(textDiv);
        contentDiv.appendChild(timeDiv);
        messageDiv.appendChild(contentDiv);

        chatMessages.appendChild(messageDiv);
        scrollToBottom();

        // If it's a bot message, read it out loud
        if (sender === 'bot' && newMessage) {
            window.speakText(text);
        }
    }

    /**
     * Show typing indicator
     */
    function showTypingIndicator() {
        if (isTyping) return;

        isTyping = true;
        const typingDiv = document.createElement('div');
        typingDiv.classList.add('message', 'bot-message', 'typing-message');

        const avatarDiv = document.createElement('div');
        avatarDiv.classList.add('message-avatar');

        const avatarIcon = document.createElement('i');
        avatarIcon.classList.add('fa-solid', 'fa-robot');

        avatarDiv.appendChild(avatarIcon);
        typingDiv.appendChild(avatarDiv);

        const contentDiv = document.createElement('div');
        contentDiv.classList.add('message-content');

        const textDiv = document.createElement('div');
        textDiv.classList.add('message-text');

        const typingIndicator = document.createElement('div');
        typingIndicator.classList.add('typing-indicator');

        for (let i = 0; i < 3; i++) {
            const dot = document.createElement('div');
            dot.classList.add('typing-dot');
            typingIndicator.appendChild(dot);
        }

        textDiv.appendChild(typingIndicator);
        contentDiv.appendChild(textDiv);
        typingDiv.appendChild(contentDiv);

        chatMessages.appendChild(typingDiv);
        scrollToBottom();
    }

    /**
     * Hide typing indicator
     */
    function hideTypingIndicator() {
        const typingMessage = document.querySelector('.typing-message');
        if (typingMessage) {
            typingMessage.remove();
        }
        isTyping = false;
    }

    /**
     * Clear chat messages with confirmation
     */
    async function clearChat() {
        if (resetting || !ready || !confirm("Start a fresh conversation? This clears this chat and its current budget state.")) return;
        resetting = true;
        sendButton.disabled = true;
        clearButton.disabled = true;
        try {
            const response = await fetch('/api/conversation/reset', {method: 'POST'});
            if (!response.ok) throw new Error('Unable to reset conversation');
            // Any response from the old chat is now obsolete.
            generation++;
            if (activeRequest) activeRequest.abort();
            activeRequest = null;
            hideTypingIndicator();
            chatMessages.querySelectorAll('.message').forEach(msg => msg.remove());
            conversationContext = {};
            chatInput.value = '';
            autoResizeTextarea();
            if (recognition && isListening) recognition.abort();
            synth.cancel();
            speakTextQueue = [];
            isSpeaking = false;
            await window.DB.db.conversations.clear();
            chatInput.focus();
        } catch (error) {
            console.error('Unable to clear conversation:', error);
            alert('Could not complete the reset. Please try Clear again.');
        } finally {
            resetting = false;
            clearButton.disabled = false;
            sendButton.disabled = !ready || !!activeRequest;
        }
    }

    /**
     * Scroll to bottom of chat messages
     */
    function scrollToBottom() {
        chatMessages.scrollTop = chatMessages.scrollHeight;
    }
});


// Make the function available globally
window.speakText = speakText;
