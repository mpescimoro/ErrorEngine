// The test of a saved connection, from its button in the list
actions['connection-test'] = async (button) => {
    toast.info('Testing connection...');
    try {
        const result = await api.post(`/api/connections/${button.dataset.connectionId}/test`);
        if (result.status === 'ok') {
            toast.success('Connection successful!');
        } else {
            toast.error(`Error: ${result.message}`);
        }
    } catch (error) {
        toast.error(`Error: ${error.message}`);
    }
};
