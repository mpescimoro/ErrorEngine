// Sends a test message through a channel, from its button in the list
actions['channel-test'] = async (button) => {
    toast.info('Sending test message...');
    try {
        const result = await api.post(`/api/channels/${button.dataset.channelId}/test`);
        if (result.success) {
            toast.success('Test message sent!');
        } else {
            toast.error(`Error: ${result.message}`);
        }
    } catch (error) {
        toast.error(`Error: ${error.message}`);
    }
};
