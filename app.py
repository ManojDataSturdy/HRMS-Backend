from assistant import Multi_agent_Conversation
from db_connection import save_chat_history, get_chat_history, get_last_n_chats_for_context, delete_all_chat_history, delete_chat_by_id


def main():
    """Main CLI interface for the CrewAI agent"""
    print("=" * 70)
    print("DataSturdy Intelligent Assistant")
    print("=" * 70)
    print("\nI can help you with:")
    print("  • Company policies, procedures, and benefits")
    print("  • Employee certification information")
    print("  • Leave tracking and management")
    print("  • Team performance and analytics")
    print("\nCommands:")
    print("  'exit' or 'quit' - End conversation")
    print("  'history' - View recent chat history")
    print("  'clear' - Clear all chat history")
    print("-" * 70 + "\n")
   
    while True:
        user_query = input("You: ").strip()
        
        if user_query.lower() in ["exit", "quit"]:
            print("\n👋 Thank you for using DataSturdy Assistant. Goodbye!")
            break
        elif user_query.lower() == "history":
            chat_history = get_chat_history(limit=10)
            print("\n--- Recent Chat History ---")
            if not chat_history:
                print("No chat history available.")
            else:
                for chat in chat_history:
                    print(f"[{chat['id']}] Q: {chat['user_query'][:50]}...\n")
            print()
            continue
        elif user_query.lower() == "clear":
            if delete_all_chat_history():
                print("✓ Chat history cleared.\n")
            continue
        
        if not user_query:
            continue
        
        print("🔄 Processing...\n")
        
        try:
            # Get previous chat context
            context = get_last_n_chats_for_context(limit=3)
            
            # Prepend context to user query if available
            if context:
                enhanced_query = f"{context}\nCurrent Question: {user_query}"
            else:
                enhanced_query = user_query
            
            # Process through Multi_agent_Conversation (routes to policy, certificate, or leave agent)
            response, process_flow = Multi_agent_Conversation(enhanced_query)
            
            # Save chat history to database
            save_chat_history(user_query, response)
            
            print("=" * 70)
            print("📋 Answer:")
            print("=" * 70)
            print(f"{response}\n")
            print("-" * 70 + "\n")
        except Exception as e:
            print(f"❌ Error occurred: {str(e)}\n")


if __name__ == "__main__":
    main()
